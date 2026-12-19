from decimal import Decimal as D
import unittest

from event_risk import summarize


class EventRiskTest(unittest.TestCase):
    def test_events_and_ordered_exits(self):
        rows = [dict(status='closed',event_id=e,condition=c,token=t,net_usd=v,exit_ms=ms)
                for e,c,t,v,ms in [('a','m','x','-5',2), ('a','m','y','2',1),
                                   ('b','q','z','-1',3), ('b','r','w','0',3)]]
        rows.append(dict(status='open'))
        result = summarize(rows, lambda r: dict(estimated_net_usd=D('-2'),stress_net_usd=D('-3')))
        self.assertEqual(result['closed_events'],2)
        self.assertEqual(result['multi_outcome_events'],1)
        self.assertEqual(result['realized_drawdown_usd'],6)
        self.assertEqual(result['largest_loss_fraction'],D('0.75'))
        self.assertEqual(result['stress_net_usd'],-12)
        self.assertIsNone(summarize(rows,lambda r: dict(estimated_net_usd=None))['stress_net_usd'])

    def test_empty_is_unknown(self):
        self.assertIsNone(summarize([],None)['paper_net_usd'])
