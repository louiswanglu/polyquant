"""从已审核的项目资料组装任务包，不调用模型或执行包内命令。"""
import json
from pathlib import Path
import re
import sys

import cases
import memory

ROOT = Path(__file__).resolve().parents[2]
SCOPES = ("", "research/", "src/", "src/bin/v7/", "deploy/", "tools/ai/")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def checked_file(root, path):
    file = root / path
    require(not Path(path).is_absolute() and file.resolve().is_relative_to(root.resolve())
            and file.is_file() and not file.is_symlink(), f"无效文件：{path}")
    return file


def read(root, path):
    text = checked_file(root, path).read_text(encoding="utf-8").strip()
    require(text, f"空文件：{path}")
    return text


def catalog(root):
    data = cases.parse(read(root, "docs/ai/manifest.json"))
    require(data["version"] == 1, "未知清单版本")
    return data


def route(root, data, name):
    task = data["commands"][name]
    owner, flow = task["owner"], task["flow"]
    spec = data["workflows"][flow]
    reviewer = spec["reviewer"]
    exempt = name in {"onboard", "handoff"} and flow == "orientation"
    require(reviewer != owner and (reviewer or exempt), f"{name}: 缺少独立复核")
    require({"safety"} <= set(spec["rules"]), f"{name}: 缺少安全规则")
    for slug in [name, owner, flow, *spec["rules"], *([reviewer] if reviewer else [])]:
        require(re.fullmatch(r"[a-z][a-z0-9-]*", slug), "非法路由标识")
    skill = f".agents/skills/pq-{name}/SKILL.md"
    workflow = f"docs/ai/workflows/{flow}.md"
    actor = f"docs/ai/agents/{owner}.md"
    rules = [f"docs/ai/rules/{key}.md" for key in spec["rules"]]
    review = f"docs/ai/agents/{reviewer}.md" if reviewer else None
    body, steps = read(root, skill), read(root, workflow)
    lines = body.splitlines()
    require(lines[:2] == ["---", f"name: pq-{name}"] and lines[2].startswith("description: ")
            and lines[2][13:].strip(' "') and lines[3] == "---", f"{skill}: 技能头不完整")
    references = re.findall(r"`([^`]+)`", next((s for s in lines if "按需定位：" in s), ""))
    require(references and references == task["context"] and workflow in body and actor in body
            and (not review or f"复核 {review}" in body) and "\n1. " in body,
            f"{name}: 技能与清单不一致")
    declared = re.findall(r"^必读规则：(.+)$", steps, re.MULTILINE)
    require(declared == ["、".join(rules)] and (not review or f"独立复核：{review}" in steps),
            f"{flow}: 工作流与清单引用不一致")
    for path in task["context"]:
        require(path.startswith(("research/", "src/", "docs/", "tools/ai/"))
                or path in ("README.md", "Cargo.toml"), "非项目上下文")
        require(".." not in Path(path).parts, "越界路径")
        checked_file(root, path)
    scopes = {s + "AGENTS.md": read(root, s + "AGENTS.md") for s in SCOPES
              if any(p.startswith(s) for p in task["context"])}
    return dict(instructions=scopes, skill=body, workflow=steps, owner=read(root, actor),
                reviewer=read(root, review) if review else None,
                rules=[read(root, path) for path in rules], context=task["context"])


def brief(packet):
    # 只假设根规则已在会话中；保留所有子目录规则及技能中的适用条件。
    instructions = dict(packet["instructions"])
    instructions["AGENTS.md"] = "须先加载根规则；未加载用 --full"
    lines = packet["skill"].splitlines()[4:]
    skill = "\n".join(s for s in lines if s and not s.startswith(("流程 docs/ai/", "按需定位：")))
    return {**packet, "instructions": instructions, "skill": skill}


def render(packet):
    return json.dumps(packet, ensure_ascii=False, separators=(",", ":"))


def check_links(root):
    home = "docs/ai/README.md"
    require(f"]({home})" in read(root, "README.md"), "根 README 缺少 AI 工作台入口")
    checked_file(root, home)
    # 只检查工作台管理的仓库相对链接；忽略外部 URL 和页内锚点。
    for folder in ("docs/ai", "docs/lessons", "docs/decisions", "docs/handoffs", "evals"):
        for path in (root / folder).rglob("*.md"):
            body = read(root, path.relative_to(root))
            for link in re.findall(r"\]\(([^)]+)\)", body):
                target = link.partition("#")[0]
                if target and "://" not in target:
                    checked_file(root, (path.parent.relative_to(root) / target).resolve().relative_to(root.resolve()))


def validate(root, data):
    check_links(root)
    names = set(data["commands"])
    found = {p.parent.name for p in (root / ".agents/skills").glob("pq-*/SKILL.md")}
    require(names and found == {"pq-" + name for name in names}, "未注册或缺失的项目技能")
    require(set(data["workflows"]) == {task["flow"] for task in data["commands"].values()},
            "缺失或闲置的工作流")
    for name in names:
        for path in route(root, data, name)["context"]:
            read(root, path)
    for scope in SCOPES:
        read(root, scope + "AGENTS.md")
    for path in ("docs/ai/README.md", "docs/ai/context.md", "docs/ai-review.md", "tools/ai/verify.sh"):
        read(root, path)


def main(args):
    data = catalog(ROOT)
    if args in ([], ["list"]):
        for name in data["commands"]:
            print("pq-" + name, read(ROOT, f".agents/skills/pq-{name}/SKILL.md").splitlines()[4][2:])
    elif args == ["check"]:
        validate(ROOT, data)
        errors = memory.check(ROOT) + cases.check(ROOT)
        if errors:
            raise ValueError("\n".join(errors))
        print(f"OK: {len(data['commands'])} 条路由，技能、工作流、研究记录和评测依据一致")
    elif len(args) >= 2 and args[0] == "plan" and args[2:] in ([], ["--full"]):
        packet = route(ROOT, data, args[1].removeprefix("pq-"))
        print(render(packet if args[2:] else brief(packet)))
    else:
        raise ValueError("用法: pq.py list | plan <技能名> [--full] | check")


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (OSError, ValueError, LookupError, TypeError, AttributeError) as exc:
        sys.exit(f"检查未通过: {exc}")
