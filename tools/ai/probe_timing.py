"""Read-only summaries of recorded probe timing. Missing trace stays unknown."""
DAY=86_400_000
LIMIT=1500

def _pct(values):
    values=sorted(values)
    if not values:
        return None
    return dict(n=len(values),p50=values[(len(values)-1)//2],
                p95=values[(len(values)*95+99)//100-1])

def _digest(rows):
    stale=dict(already_old_at_request=0,aged_during_request=0,
               before_confirmation_masked_by_stale=0,missing_timing=0,inconsistent=0,
               age_at_request_ms=[],age_at_check_ms=[])
    before=dict(confirmed_after_exchange=0,quote_age_at_confirmation_ms=[])
    invalid=0
    for reason, values in rows:
        if reason not in ("stale","before_confirmation"):
            continue
        if any(type(v) is not int for v in values):
            if reason=="stale":
                stale["missing_timing"]+=1
            continue
        confirmed,request,received,checked,exchange=values
        if not confirmed<=request<=received<=checked or exchange>received:
            invalid+=1
            if reason=="stale":
                stale["inconsistent"]+=1
            continue
        if reason=="before_confirmation":
            if exchange>=confirmed:
                invalid+=1
                continue
            before["confirmed_after_exchange"]+=1
            before["quote_age_at_confirmation_ms"].append(confirmed-exchange)
            continue
        age_request=request-exchange
        age_check=checked-exchange
        if age_check<=LIMIT:
            stale["inconsistent"]+=1
        elif exchange<confirmed:
            # evaluate_depth checks stale before before_confirmation. This row
            # cannot distinguish temporal staleness as a cause; do not call it old.
            stale["before_confirmation_masked_by_stale"]+=1
        elif age_request>LIMIT:
            stale["already_old_at_request"]+=1
            stale["age_at_request_ms"].append(age_request)
            stale["age_at_check_ms"].append(age_check)
        else:
            stale["aged_during_request"]+=1
            stale["age_at_request_ms"].append(age_request)
            stale["age_at_check_ms"].append(age_check)
    out=dict(stale=stale,before_confirmation=before,invalid_clock=invalid)
    for section in (stale,before):
        for key,value in list(section.items()):
            if isinstance(value,list):
                section[key]=_pct(value) or dict(n=0,p50=None,p95=None)
    return out

def summary(db,start,end):
    exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='breadth_probe_timing'").fetchone()
    if not exists:
        return None
    if type(start) is not int or type(end) is not int or not 0<end-start<=30*DAY:
        raise ValueError("invalid timing window")
    rows=db.execute("""SELECT reason,confirmed_ms,request_ms,received_ms,checked_ms,exchange_ms,
                              source,stamp FROM breadth_probe_timing""").fetchall()
    columns={row[1] for row in db.execute("PRAGMA table_info(breadth_probe_timing)")}
    extra={"ws_state","ws_reason"} <= columns
    if extra:
        rows=db.execute("SELECT reason,confirmed_ms,request_ms,received_ms,checked_ms,exchange_ms, source,stamp,ws_state,ws_reason,ws_exchange_ms,ws_updated_ms,token FROM breadth_probe_timing").fetchall()
    else:
        rows=db.execute("SELECT reason,confirmed_ms,request_ms,received_ms,checked_ms,exchange_ms, source,stamp FROM breadth_probe_timing").fetchall()
    inside=[r for r in rows if type(r[7]) is int and start<=r[7]<end]
    ws_states=None
    ws_tokens=0
    if extra:
        ws_states={}
        for r in inside:
            if r[6]!="ws":
                continue
            state=r[8] if r[8] in ("absent","invalid","present","rejected") else "unknown"
            ws_states[state]=ws_states.get(state,0)+1
            if isinstance(r[12],str) and r[12]:
                ws_tokens+=1
    reasons={}
    sources={}
    missing={}
    complete=0
    for row in inside:
        reason=row[0]; values=row[1:6]; source=row[6]
        label=reason if reason in ("stale","before_confirmation","ok","thin","chase",
                                   "empty","minimum","invalid","timeout","unavailable","identity","clock","no_snapshot") else "other"
        reasons[label]=reasons.get(label,0)+1
        source=source if source in ("ws","rest") else "other"
        sources[source]=sources.get(source,0)+1
        if reason=="no_snapshot":
            # No quote was returned; there is no quote timestamp to be missing.
            continue
        if any(type(v) is not int for v in values[:5]):
            missing[label]=missing.get(label,0)+1
        else:
            complete+=1
    d=_digest([(r[0],r[1:6]) for r in inside])
    return dict(rows=len(inside),out_of_window=len(rows)-len(inside),reasons=reasons,sources=sources,
                ws_states=ws_states,ws_tokens=ws_tokens,
                missing_timing_by_reason=dict(sorted(missing.items())),
                coverage=dict(complete_timing=complete,missing_timing=sum(missing.values()),
                              invalid_clock=d["invalid_clock"]),
                **d,stale_limit_ms=LIMIT,
                note="Recorded attempts only; missing trace is unknown. Masked early quotes are not pre-request staleness.")
