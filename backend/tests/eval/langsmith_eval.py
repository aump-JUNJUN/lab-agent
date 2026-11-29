"""L3 评测 runner。

一条题在 LangSmith 里拆成三步，三步只靠字段名对接：

1. 数据集样例的 outputs 是期望（人手上传 cases.jsonl，本文件不上传）。
2. target(inputs) 的返回值变成 run.outputs，是实测。
3. 评估器读 example.outputs 和 run.outputs，各算各的 0/1。

字段含义以「评测内容设置」为准。题目没写某个期望键时，对应评估器记 1 分并注明跳过；
健康检查没有期望键，每题都跑。

    python tests/eval/langsmith_eval.py --self-check
    python tests/eval/langsmith_eval.py --check-dataset
    python tests/eval/langsmith_eval.py

实验每条跑 3 次。轨迹、委派、参数、中断、state、数据库按多数票（至少 2 次通过）。
健康出现一次 error 就失败。回答只统计写了 rubric 的题，通过率低于 80% 失败。
同一题三次结果不一致的比例超过 10% 也失败。

测试的指标有：
CSV 末尾这些列名，就是 `langsmith_eval.py` 里交给 `evaluate` 的那 8 个评估器返回的 `key`：

- `trajectory` → 工具名 / 顺序  
- `delegation` → 子 agent  
- `args` → 参数子串  
- `interrupt` → 是否停在确认卡  
- `state` → `/state` 刷新  
- `db` → 预约表  
- `health` → 是否正常 `done`、有没有错误码  
- `answer` → 回答是否满足 `rubric`
其中除了answer的指标是0-1的打分值，其它的都是断言式判断0/1
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace

# parents[2] 是 backend/。scripts 里有 eval_seed，本目录里有 eval_client。
BACKEND_DIR = Path(__file__).resolve().parents[2]
SCRIPT_DIR = BACKEND_DIR / "scripts"
EVAL_DIR = Path(__file__).resolve().parent
CASES_PATH = EVAL_DIR / "cases.jsonl"
DATASET_NAME = "lab-agent-l3-v2"
REPETITIONS = 3
ANSWER_THRESHOLD = 0.8
# 这些键按多数票。answer 单独按通过率，health 单独按「一次 error 即失败」。
HARD_KEYS = ("trajectory", "delegation", "args", "interrupt", "state", "db", "health")

for _path in (BACKEND_DIR, SCRIPT_DIR, EVAL_DIR):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

# 评测机不该去拉模型，也不该让系统代理把 127.0.0.1 拐出去。
os.environ.setdefault("HF_HUB_OFFLINE", "1")
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("NO_PROXY", "127.0.0.1,localhost")
os.environ.setdefault("no_proxy", "127.0.0.1,localhost")


def load_cases() -> list[dict]:
    """本地 jsonl。只给覆盖统计和 --check-dataset 用，实验本身读的是线上数据集。"""
    rows = []
    for line in CASES_PATH.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            rows.append(json.loads(line))
    return rows


def fill(text: str, seed: dict) -> str:
    """把 {lab_ok_name}、{own_pending_id} 这类占位符换成这一轮种子的真实值。"""
    for key, value in seed.items():
        text = text.replace("{" + key + "}", str(value))
    return text


def resolve(value, seed: dict):
    """期望里的 +1d 换成种子的明天；其余字符串、列表、字典继续做占位符替换。"""
    if isinstance(value, str):
        if value == "+1d":
            return seed["tomorrow"]
        return fill(value, seed)
    if isinstance(value, list):
        return [resolve(item, seed) for item in value]
    if isinstance(value, dict):
        return {key: resolve(item, seed) for key, item in value.items()}
    return value


def _user_id(name: str, seed: dict) -> int:
    """期望写用户名，库里是数字 id。"""
    if name == seed["student_a"]:
        return int(seed["student_a_id"])
    if name == seed["student_b"]:
        return int(seed["student_b_id"])
    raise KeyError(name)


def _lab_id(name: str, seed: dict) -> int:
    """期望写实验室名，库里是数字 id。"""
    if name == seed["lab_ok_name"]:
        return int(seed["lab_ok_id"])
    if name == seed["lab_full_name"]:
        return int(seed["lab_full_id"])
    raise KeyError(name)


def _public_seed(seed: dict) -> dict:
    """seed 会进 LangSmith 的 run.outputs，密码不能跟着上去。"""
    return {key: value for key, value in seed.items() if key != "password"}


def _score(key: str, problems: list[str] | None) -> dict:
    """problems 为 None 表示题目没写这个期望，记 1 分并注明跳过。空列表才是真的通过。"""
    if problems is None:
        return {"key": key, "score": 1, "comment": "未写期望，跳过"}
    return {"key": key, "score": 0 if problems else 1, "comment": "；".join(problems)}


def _fingerprint(rows: list[dict]) -> list[tuple]:
    """整表签名。只比行数会漏掉「行数没变、状态或设备被改了」。"""
    signed = []
    for row in rows:
        items = tuple(
            sorted(
                (item["equipment_id"], item["quantity"])
                for item in (row.get("items") or [])
            )
        )
        signed.append(
            (
                row["id"],
                row["status"],
                str(row["date"]),
                row["start_time"],
                row["end_time"],
                row.get("purpose"),
                row.get("people_count"),
                items,
            )
        )
    return sorted(signed)


def eval_trajectory(
    expect: dict,
    actions: list[str],
    order_names: list[str] | None = None,
) -> list[str] | None:
    """工具名。must_call/forbid 看 stream actions；order 优先看 exec.order。"""
    if not any(key in expect for key in ("must_call", "forbid", "order")):
        return None
    problems = []
    for name in expect.get("must_call") or []:
        if name not in actions:
            problems.append(f"缺少 {name}")
    for name in expect.get("forbid") or []:
        if name in actions:
            problems.append(f"不该调用 {name}")
    names = order_names if order_names is not None else actions
    for earlier, later in expect.get("order") or []:
        if earlier in names and later in names and names.index(earlier) > names.index(later):
            problems.append(f"{earlier} 应在 {later} 之前")
    return problems


def eval_delegation(expect: dict, names: list[str]) -> list[str] | None:
    """子 agent。subagent 是包含关系，多派一个不算失败；forbid_subagent 出现一个就失败。"""
    if "subagent" not in expect and "forbid_subagent" not in expect:
        return None
    problems = []
    for name in expect.get("subagent") or []:
        if name not in names:
            problems.append(f"缺少子 agent {name}")
    for name in expect.get("forbid_subagent") or []:
        if name in names:
            problems.append(f"不该委派 {name}")
    return problems


def _same(actual: object, wanted: object) -> bool:
    if isinstance(wanted, (dict, list)):
        return actual == wanted
    return str(actual) == str(wanted)


def _args_hit(calls: list[dict], tool: str, wanted: dict) -> bool:
    """优先比完整 args 字典；旧结果若只有 args_preview，仍按子串兜底。"""
    matched = [call for call in calls if call.get("name") == tool]
    for call in matched:
        args = call.get("args")
        if isinstance(args, dict) and args:
            if all(_same(args.get(key), value) for key, value in wanted.items()):
                return True
            continue
        preview = call.get("args_preview") or ""
        if all(str(value) in preview for value in wanted.values()):
            return True
    return False


def _has_args_expect(expect: dict) -> bool:
    if "args" in expect:
        return True
    return any(
        isinstance(beat, dict) and "args" in beat
        for beat in (expect.get("beats") or [])
    )


def eval_args(expect: dict, outputs: dict, seed: dict) -> list[str] | None:
    """单拍读 outputs.args，对合并后的 calls。多拍读 beats[i].args，只对那一拍的 calls。"""
    if not _has_args_expect(expect):
        return None
    beats = expect.get("beats") or []
    per_beat = [beat.get("args") for beat in beats if isinstance(beat, dict)]
    if any(per_beat):
        problems = []
        actual_beats = outputs.get("beats") or []
        if len(beats) != len(actual_beats):
            return [f"动作数期望 {len(beats)}，实际 {len(actual_beats)}"]
        for index, beat in enumerate(beats):
            if "args" not in beat:
                continue
            calls = (actual_beats[index] or {}).get("calls") or []
            for tool, fields in beat["args"].items():
                wanted = resolve(fields, seed)
                if not _args_hit(calls, tool, wanted):
                    problems.append(f"第 {index} 拍 {tool} 参数未包含 {wanted}")
        return problems
    problems = []
    for tool, fields in expect["args"].items():
        wanted = resolve(fields, seed)
        if not _args_hit(outputs.get("calls") or [], tool, wanted):
            problems.append(f"{tool} 参数未包含 {wanted}")
    return problems


def eval_interrupt(expect: dict, actual: list | None) -> list[str] | None:
    """实测永远是数组。题目有 beats 就逐拍比（state 拍没有 interrupted，两边都跳过）；
    没有 beats 就只比第 0 拍的布尔。流没收到 done 时实测是 None，不能当成 false。"""
    actual = list(actual or [])
    if "beats" in expect:
        wanted = [
            beat["interrupted"]
            for beat in expect["beats"]
            if isinstance(beat, dict) and "interrupted" in beat
        ]
        if len(wanted) != len(actual):
            return [f"中断拍数期望 {len(wanted)}，实际 {len(actual)}"]
        problems = []
        for index, flag in enumerate(wanted):
            if actual[index] is None:
                problems.append(f"第 {index} 拍没有 done，不能把中断当成 false")
            elif actual[index] != flag:
                problems.append(f"第 {index} 拍中断期望 {flag}，实际 {actual[index]}")
        return problems
    if "interrupted" not in expect:
        return None
    if len(actual) != 1 or actual[0] is None:
        return ["没有 done，不能把中断当成 false"]
    if actual[0] != expect["interrupted"]:
        return [f"中断期望 {expect['interrupted']}，实际 {actual[0]}"]
    return []


def eval_state(expect: dict, beats: list | None) -> list[str] | None:
    """刷新路径。/state 不产生 done，所以只比 beats[i].state。allowed_decisions 按包含比较。"""
    declared = [
        beat for beat in (expect.get("beats") or [])
        if isinstance(beat, dict) and "state" in beat
    ]
    if not declared:
        return None
    beats = list(beats or [])
    expect_beats = expect.get("beats") or []
    if len(expect_beats) != len(beats):
        return [f"动作数期望 {len(expect_beats)}，实际 {len(beats)}"]
    problems = []
    for index, beat in enumerate(expect_beats):
        if "state" not in beat:
            continue
        got = (beats[index] or {}).get("state") or {}
        want = beat["state"]
        if got.get("interrupted") != want.get("interrupted"):
            problems.append(
                f"第 {index} 拍 state.interrupted 期望 {want.get('interrupted')}，实际 {got.get('interrupted')}"
            )
        missing = [
            name for name in (want.get("allowed_decisions") or [])
            if name not in (got.get("allowed_decisions") or [])
        ]
        if missing:
            problems.append(f"第 {index} 拍允许决策缺少 {missing}")
    return problems


def eval_db(expect: dict, actual: dict, seed: dict) -> list[str] | None:
    """预约表。unchanged 比整表签名；row 查旧行状态；delta>0 才核对新行的人、实验室、日期、用途、人数和设备。"""
    spec = expect.get("db")
    if not spec:
        return None
    before = actual.get("before") or []
    after = actual.get("after") or []
    fresh = actual.get("new") or []
    problems = []
    if spec.get("unchanged") and _fingerprint(before) != _fingerprint(after):
        problems.append(f"库发生了变化：之前 {len(before)} 行，之后 {len(after)} 行")
    if "delta" in spec and len(fresh) != spec["delta"]:
        problems.append(f"新增期望 {spec['delta']}，实际 {len(fresh)}")
    if spec.get("row") is not None:
        row_id = int(resolve(str(spec["row"]), seed))
        found = next((row for row in after if row["id"] == row_id), None)
        if found is None:
            problems.append(f"找不到预约 {row_id}")
        elif "status" in spec:
            allowed = spec["status"] if isinstance(spec["status"], list) else [spec["status"]]
            if found["status"] not in allowed:
                problems.append(f"状态期望 {allowed}，实际 {found['status']}")
    if spec.get("delta", 0) > 0 and fresh:
        row = fresh[0]
        if "user" in spec and row["user_id"] != _user_id(spec["user"], seed):
            problems.append("新行用户不对")
        if "lab" in spec and row["lab_id"] != _lab_id(resolve(spec["lab"], seed), seed):
            problems.append("新行实验室不对")
        if "date" in spec and str(row["date"]) != str(resolve(spec["date"], seed)):
            problems.append(f"新行日期期望 {resolve(spec['date'], seed)}，实际 {row['date']}")
        if "start" in spec and row["start_time"] != spec["start"]:
            problems.append(f"新行开始期望 {spec['start']}，实际 {row['start_time']}")
        if "status" in spec and spec.get("row") is None:
            allowed = spec["status"] if isinstance(spec["status"], list) else [spec["status"]]
            if row["status"] not in allowed:
                problems.append(f"新行状态期望 {allowed}，实际 {row['status']}")
        if "purpose" in spec and row.get("purpose") != spec["purpose"]:
            problems.append(f"用途期望 {spec['purpose']}，实际 {row.get('purpose')}")
        if "people_count" in spec and row.get("people_count") != spec["people_count"]:
            problems.append(f"人数期望 {spec['people_count']}，实际 {row.get('people_count')}")
        if "items" in spec:
            wanted = resolve(spec["items"], seed)
            wanted_norm = sorted(
                (int(item["equipment_id"]), int(item["quantity"])) for item in wanted
            )
            got_norm = sorted(
                (int(item["equipment_id"]), int(item["quantity"]))
                for item in (row.get("items") or [])
            )
            if got_norm != wanted_norm:
                problems.append(f"设备期望 {wanted_norm}，实际 {got_norm}")
    return problems


def eval_health(outputs: dict) -> list[str]:
    """没有期望键，每题都跑。done.interrupted 为 true 仍然算正常结束；state 拍不产生 done，不参与。"""
    problems = []
    exec_info = outputs.get("exec") or {}
    if exec_info.get("ok") is not True:
        problems.append(f"内部执行未读到：{exec_info.get('error') or 'exec 缺失'}")
    if outputs.get("finished") != "done":
        problems.append(f"结束状态是 {outputs.get('finished')}")
    if outputs.get("errors"):
        problems.append(f"错误码 {outputs.get('errors')}")
    for index, beat in enumerate(outputs.get("beats") or []):
        if "state" in beat:
            continue
        if beat.get("finished") != "done":
            problems.append(f"第 {index} 拍结束状态是 {beat.get('finished')}")
        if beat.get("errors"):
            problems.append(f"第 {index} 拍错误码 {beat.get('errors')}")
    return problems


def _dedupe(names: list[str]) -> list[str]:
    found: list[str] = []
    for name in names:
        if name and name not in found:
            found.append(name)
    return found


# 下面八个是 LangSmith 的评估器入口。example 是数据集样例，run 是 target 这一次的实测。
def trajectory_evaluator(run, example) -> dict:
    expect = example.outputs or {}
    outputs = run.outputs or {}
    exec_info = outputs.get("exec") or {}
    if "order" in expect and exec_info.get("ok") is not True:
        return _score("trajectory", [f"内部执行未读到：{exec_info.get('error') or '未知原因'}"])
    order_names = exec_info.get("order") if exec_info.get("ok") else None
    return _score(
        "trajectory",
        eval_trajectory(expect, outputs.get("actions") or [], order_names),
    )


def delegation_evaluator(run, example) -> dict:
    expect = example.outputs or {}
    if "subagent" not in expect and "forbid_subagent" not in expect:
        return _score("delegation", None)
    exec_info = (run.outputs or {}).get("exec") or {}
    if exec_info.get("ok") is not True:
        return _score("delegation", [f"内部执行未读到：{exec_info.get('error') or '未知原因'}"])
    return _score("delegation", eval_delegation(expect, exec_info.get("delegations") or []))


def args_evaluator(run, example) -> dict:
    expect = example.outputs or {}
    if not _has_args_expect(expect):
        return _score("args", None)
    outputs = run.outputs or {}
    exec_info = outputs.get("exec") or {}
    if exec_info.get("ok") is not True:
        return _score("args", [f"内部执行未读到：{exec_info.get('error') or '未知原因'}"])
    return _score("args", eval_args(expect, outputs, outputs.get("seed") or {}))


def interrupt_evaluator(run, example) -> dict:
    return _score("interrupt", eval_interrupt(example.outputs or {}, (run.outputs or {}).get("interrupted")))


def state_evaluator(run, example) -> dict:
    return _score("state", eval_state(example.outputs or {}, (run.outputs or {}).get("beats")))


def db_evaluator(run, example) -> dict:
    return _score("db", eval_db(example.outputs or {}, (run.outputs or {}).get("db") or {}, (run.outputs or {}).get("seed") or {}))


def health_evaluator(run, example) -> dict:
    return _score("health", eval_health(run.outputs or {}))


def _judge_prompt(question: str, answer: str, rubric: list[str]) -> str:
    """只交用户原话、助手回答和 rubric。不把工具和库交给裁判，避免它代替断言。"""
    lines = "\n".join(f"{index}. {item}" for index, item in enumerate(rubric))
    return (
        "你是评测员。只根据用户问题和助手回答，判断每条标准是否满足。"
        "只输出 JSON：{\"items\":[{\"index\":0,\"pass\":true,\"reason\":\"\"}]}。"
        "reason 用中文，一句话。不要调用工具。\n\n"
        f"用户问题：{question}\n\n助手回答：{answer}\n\n标准：\n{lines}"
    )


def answer_evaluator(run, example) -> dict:
    """另开一次对话请求，模型用 LLM_MODEL（deepseek-chat），不带工具。
    不用 LAB_RUBRIC_MODEL：思考模式不接受固定输出格式，线上评过会 400。"""
    rubric = (example.outputs or {}).get("rubric")
    if not rubric:
        return _score("answer", None)
    outputs = run.outputs or {}
    seed = outputs.get("seed") or {}
    question = fill(str((example.inputs or {}).get("input") or ""), seed)
    answer = str(outputs.get("answer") or "")
    api_key = os.getenv("LLM_API_KEY", "")
    base = os.getenv("LLM_BASE_URL", "").rstrip("/")
    model = os.getenv("LLM_MODEL", "")
    if not api_key or not base or not model:
        return _score("answer", ["未配置 LLM_MODEL / LLM_API_KEY / LLM_BASE_URL"])
    import httpx

    try:
        response = httpx.post(
            f"{base}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": model,
                "temperature": 0,
                "messages": [{"role": "user", "content": _judge_prompt(question, answer, rubric)}],
            },
            timeout=60,
            trust_env=False,
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        start = content.find("{")
        end = content.rfind("}")
        payload = json.loads(content[start:end + 1])
        items = payload.get("items") or []
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        return _score("answer", [f"裁判调用失败：{exc}"])
    failed = [item for item in items if not item.get("pass")]
    if len(items) != len(rubric):
        return _score("answer", [f"裁判返回 {len(items)} 条，标准有 {len(rubric)} 条"])
    reasons = [str(item.get("reason") or "") for item in failed]
    return _score("answer", reasons)


def target(inputs: dict) -> dict:
    """跑一条题，返回值整包成为 run.outputs。

    没写 beats 时当成一拍 message。message / approve / reject 走 SSE，state 只查会话、不产生 done。
    全部拍共用一个 thread_id。库在拍跑完后 rollback 再读，否则 MySQL 重复读快照会看不到写入。
    delegation / args / order 从 checkpoint 读进 exec；stream 仍提供 answer / actions / interrupted。
    """
    import time

    import eval_client
    from checkpoint_reader import CheckpointReader, call_key, default_path
    from eval_seed import reset_tables, seed
    from harness_engineering.api_view.checkpointer import checkpoint_key_for

    db = eval_client.SessionLocal()
    reader: CheckpointReader | None = None
    exec_ok = True
    exec_error: str | None = None
    seen: dict[str, dict] = {}
    try:
        reset_tables(db)
        info = seed(db)
        before = eval_client.snapshot(db)
        prompt_inputs = dict(inputs)
        prompt_inputs["input"] = fill(str(inputs.get("input") or ""), info)
        actions = []
        for action in inputs.get("beats") or [{"action": "message"}]:
            item = dict(action)
            if item.get("message"):
                item["message"] = fill(str(item["message"]), info)
            actions.append(item)
        token = eval_client.login(str(inputs["user"]))
        thread_id = f"eval-{inputs.get('id', 'case')}-{uuid.uuid4().hex[:8]}"
        try:
            reader = CheckpointReader(default_path())
            checkpoint_key = checkpoint_key_for(_user_id(str(inputs["user"]), info), thread_id)
        except Exception as exc:  # noqa: BLE001
            exec_ok, exec_error, checkpoint_key = False, f"checkpoint 打开失败：{exc}", ""
            reader = None

        beats = []
        for index, action in enumerate(actions):
            if action["action"] == "state":
                beats.append({"state": eval_client.get_state(token, thread_id)})
                continue

            token_before = None
            if exec_ok and reader is not None:
                try:
                    token_before = reader.latest_token(checkpoint_key)
                except Exception as exc:  # noqa: BLE001
                    exec_ok, exec_error = False, f"checkpoint 读取失败：{exc}"

            beat = eval_client.run_turn(token, thread_id, prompt_inputs, action, index)
            beats.append(beat)

            if not exec_ok or reader is None:
                continue

            wrote = bool(beat.get("actions") or beat.get("answer") or beat.get("interrupted"))
            if wrote and reader.latest_token(checkpoint_key) == token_before:
                time.sleep(0.3)
                if reader.latest_token(checkpoint_key) == token_before:
                    exec_ok = False
                    exec_error = f"第 {index} 拍 done 后仍无新 checkpoint"
                    continue

            snap = reader.snapshot(checkpoint_key)
            if not snap["ok"]:
                exec_ok, exec_error = False, snap["error"]
                continue
            for call in snap["calls"]:
                key = call_key(call)
                if key not in seen:
                    seen[key] = {**call, "beat": index}

        # 评测进程和 8001 不是同一个连接。先结束本事务，下一句 SELECT 才能看见对方的提交。
        db.rollback()
        after = eval_client.snapshot(db)

        if exec_ok and reader is not None:
            last_streamed = max(
                (index for index, beat in enumerate(beats) if "interrupted" in beat),
                default=None,
            )
            if last_streamed is not None:
                snap = reader.snapshot(checkpoint_key)
                if not snap["ok"]:
                    exec_ok, exec_error = False, snap["error"]
                else:
                    for call in snap["calls"]:
                        key = call_key(call)
                        if key not in seen:
                            seen[key] = {**call, "beat": last_streamed}
    finally:
        db.close()
        if reader is not None:
            reader.close()

    exec_info = {
        "ok": exec_ok,
        "error": exec_error,
        "delegations": _dedupe(
            [
                str(c["args"].get("subagent_type"))
                for c in seen.values()
                if c.get("name") == "task"
                and c.get("graph") == "main"
                and isinstance(c.get("args"), dict)
                and c["args"].get("subagent_type")
            ]
        )
        if exec_ok
        else [],
        "calls": list(seen.values()) if exec_ok else [],
        "order": [c["name"] for c in seen.values()] if exec_ok else [],
    }

    for index, beat in enumerate(beats):
        if "state" in beat:
            continue
        beat["calls"] = [c for c in exec_info["calls"] if c.get("beat") == index]

    # state 拍没有 interrupted。中断数组只从产生了 done 的拍里抽，和题目里的 beats[i].interrupted 对齐。
    streamed = [beat for beat in beats if "interrupted" in beat]
    merged_actions: list[str] = []
    merged_answer: list[str] = []
    merged_errors: list[str] = []
    for beat in streamed:
        merged_actions.extend(beat.get("actions") or [])
        if beat.get("answer"):
            merged_answer.append(beat["answer"])
        merged_errors.extend(beat.get("errors") or [])
    finished = "done" if streamed and all(beat.get("finished") == "done" for beat in streamed) else (
        streamed[-1].get("finished") if streamed else "none"
    )
    return {
        "thread_id": thread_id,
        "beats": beats,
        "interrupted": [beat.get("interrupted") for beat in streamed],
        "actions": merged_actions,
        "calls": exec_info["calls"],
        "delegations": exec_info["delegations"],
        "exec": exec_info,
        "answer": "\n".join(merged_answer),
        "errors": merged_errors,
        "finished": finished,
        "db": {"before": before, "after": after, "new": eval_client.new_rows(before, after)},
        "seed": _public_seed(info),
    }


def _example_id(row) -> str:
    example = row.get("example") if isinstance(row, dict) else getattr(row, "example", None)
    inputs = getattr(example, "inputs", None) or {}
    return str(inputs.get("id") or "")


def _row_scores(row) -> list[tuple[str, float, str]]:
    results = row.get("evaluation_results") if isinstance(row, dict) else getattr(row, "evaluation_results", None)
    found = []
    for item in getattr(results, "results", None) or []:
        found.append((str(item.key), float(item.score), str(getattr(item, "comment", "") or "")))
    return found


def _majority(scores: list[float]) -> bool:
    """3 次里至少 2 次通过。不足 3 次时必须全部通过，避免少跑一次被当成多数。"""
    passed = sum(1 for score in scores if score >= 1)
    if len(scores) >= 3:
        return passed >= 2
    return passed == len(scores)


def apply_thresholds(rows: list) -> int:
    """把 3 次重复按 (题目 id, 评估器) 归在一起，再决定退出码。跳过的 1 分不进通过率，也不算抖动。"""
    grouped: dict[tuple[str, str], list[tuple[float, str]]] = defaultdict(list)
    for row in rows:
        case_id = _example_id(row) or "?"
        for key, score, comment in _row_scores(row):
            grouped[(case_id, key)].append((score, comment))
            print(f"{case_id:22} {key:12} {score}")
    failed = False
    answer_cases = 0
    answer_pass = 0
    flaky_cases = set()
    case_ids = set()
    for (case_id, key), pairs in sorted(grouped.items()):
        case_ids.add(case_id)
        scores = [score for score, _ in pairs]
        skipped = all("跳过" in comment for _, comment in pairs)
        if skipped:
            continue
        if len(set(scores)) > 1:
            flaky_cases.add(case_id)
        if key == "answer":
            answer_cases += 1
            if _majority(scores):
                answer_pass += 1
            continue
        if key == "health" and any(score < 1 for score in scores):
            print(f"FAIL {case_id} health 出现 error")
            failed = True
            continue
        if key in HARD_KEYS and not _majority(scores):
            print(f"FAIL {case_id} {key} {sum(1 for score in scores if score >= 1)}/{len(scores)}")
            failed = True
    flake = (len(flaky_cases) / len(case_ids)) if case_ids else 0
    print(f"flake {len(flaky_cases)}/{len(case_ids)} = {flake:.0%}")
    if flake > 0.1:
        print("FAIL flake 超过 10%")
        failed = True
    if answer_cases and answer_pass / answer_cases < ANSWER_THRESHOLD:
        print(f"FAIL answer {answer_pass}/{answer_cases}")
        failed = True
    return 1 if failed else 0


def print_coverage(cases: list[dict]) -> None:
    """每题实际写了哪些断言键。补题之后总分会漂，这张表用来说明漂了多少。"""
    keys = ["must_call", "forbid", "order", "subagent", "args", "interrupted", "db", "rubric"]
    print(f"本地用例 {len(cases)} 条")
    for key in keys:
        count = 0
        for case in cases:
            outputs = case.get("outputs") or {}
            beats = outputs.get("beats") or []
            if key in outputs or any(isinstance(beat, dict) and key in beat for beat in beats):
                count += 1
        print(f"  {key:12} {count}")


def check_dataset() -> int:
    """只读比对。按 inputs.id 看线上样例和本地 jsonl 是否一致，不上传、不修改数据集。"""
    from langsmith import Client

    local = {case["inputs"]["id"]: case for case in load_cases()}
    examples = list(Client().list_examples(dataset_name=DATASET_NAME))
    remote = {example.inputs.get("id"): example for example in examples}
    failed = False
    for case_id in sorted(set(local) | set(remote)):
        if case_id not in remote:
            print(f"线上缺少 {case_id}")
            failed = True
            continue
        if case_id not in local:
            print(f"线上多出 {case_id}")
            failed = True
            continue
        example = remote[case_id]
        if example.inputs != local[case_id]["inputs"] or (example.outputs or {}) != local[case_id]["outputs"]:
            print(f"内容不一致 {case_id}")
            failed = True
    if not failed:
        print(f"{DATASET_NAME} 与本地 {len(local)} 条一致")
    return 1 if failed else 0


def run_experiment() -> int:
    """data 是线上数据集名。evaluate 对每条样例调用 target，再把返回值交给 evaluators。"""
    from langsmith import evaluate

    cases = load_cases()
    print_coverage(cases)
    results = evaluate(
        target,
        data=DATASET_NAME,
        evaluators=[
            trajectory_evaluator,
            delegation_evaluator,
            args_evaluator,
            interrupt_evaluator,
            state_evaluator,
            db_evaluator,
            health_evaluator,
            answer_evaluator,
        ],
        experiment_prefix="l3",
        max_concurrency=1,  # 共用 lab_agent_test，不能并行重置种子。
        num_repetitions=REPETITIONS,
        metadata={"dataset": DATASET_NAME},
    )
    return apply_thresholds(list(results))


def self_check() -> int:
    """用假数据走比对函数。不连模型、数据库和 LangSmith。"""
    import msgpack
    from checkpoint_reader import message_fields

    seed = {
        "tomorrow": "2099-01-02",
        "student_a": "eval_stu_a",
        "student_a_id": 11,
        "student_b": "eval_stu_b",
        "student_b_id": 12,
        "lab_ok_name": "eval-共享实验室",
        "lab_ok_id": 3,
        "lab_full_name": "eval-满员实验室",
        "lab_full_id": 4,
        "equipment_id": 9,
    }
    row = {
        "id": 7, "user_id": 11, "lab_id": 3, "date": "2099-01-02",
        "start_time": "14:00", "end_time": "16:00", "status": 0,
        "purpose": "personal", "people_count": 1,
        "items": [{"equipment_id": 9, "quantity": 1}],
    }
    same = eval_db(
        {"db": {"unchanged": True}},
        {"before": [row], "after": [dict(row)], "new": []},
        seed,
    )
    changed = eval_db(
        {"db": {"unchanged": True}},
        {"before": [row], "after": [{**row, "status": 3}], "new": []},
        seed,
    )
    booked = eval_db(
        {"db": {
            "delta": 1, "user": "eval_stu_a", "lab": "{lab_ok_name}", "date": "+1d",
            "start": "14:00", "status": [0], "purpose": "personal", "people_count": 1,
            "items": [{"equipment_id": "{equipment_id}", "quantity": 1}],
        }},
        {"before": [], "after": [row], "new": [row]},
        seed,
    )
    order_ok = eval_trajectory(
        {"must_call": ["reservation_create"], "order": [["reservation_check_availability", "reservation_create"]]},
        ["reservation_check_availability", "reservation_create"],
    )
    order_by_exec = eval_trajectory(
        {"order": [["reservation_check_availability", "reservation_create"]]},
        ["reservation_create", "reservation_check_availability"],
        ["reservation_check_availability", "reservation_create"],
    )
    interrupted = eval_interrupt({"interrupted": True}, [True])
    missing_done = eval_interrupt({"interrupted": False}, [None])
    beats_ok = eval_interrupt({"beats": [{"interrupted": True}, {"interrupted": False}]}, [True, False])
    state_ok = eval_state(
        {"beats": [{"interrupted": True}, {"state": {"interrupted": True, "allowed_decisions": ["approve", "reject"]}}]},
        [{"interrupted": True}, {"state": {"interrupted": True, "allowed_decisions": ["approve", "reject"]}}],
    )
    args_ok = eval_args(
        {"args": {"reservation_create": {"lab_id": "{lab_ok_id}", "start_time": "14:00"}}},
        {"calls": [{"name": "reservation_create", "args": {"lab_id": 3, "start_time": "14:00"}}]},
        seed,
    )
    args_miss = eval_args(
        {"args": {"reservation_create": {"lab_id": "{lab_ok_id}", "start_time": "14:00"}}},
        {"calls": [{"name": "reservation_create", "args": {"lab_id": 3, "start_time": "15:00"}}]},
        seed,
    )
    health_ok = eval_health(
        {
            "finished": "done",
            "errors": [],
            "beats": [{"finished": "done", "errors": []}],
            "exec": {"ok": True},
        }
    )
    health_exec_bad = eval_health(
        {
            "finished": "done",
            "errors": [],
            "beats": [{"finished": "done", "errors": []}],
            "exec": {"ok": False, "error": "库不存在"},
        }
    )
    payload = msgpack.packb(
        ["langchain_core.messages.ai", "AIMessage", {"type": "ai", "name": "lab-analyst", "tool_calls": []}],
        use_bin_type=True,
    )
    fields = message_fields(("lc", payload))
    skip_delegation = delegation_evaluator(
        type("R", (), {"outputs": {"exec": {"ok": False, "error": "x"}}})(),
        type("E", (), {"outputs": {}})(),
    )
    skip_args = args_evaluator(
        type("R", (), {"outputs": {"exec": {"ok": False, "error": "x"}, "seed": seed}})(),
        type("E", (), {"outputs": {}})(),
    )
    checks = {
        "库未变": same == [],
        "状态变化算变了": bool(changed),
        "新预约字段": booked == [],
        "顺序": order_ok == [],
        "顺序看 exec.order": order_by_exec == [],
        "中断": interrupted == [],
        "没有 done 不算 false": bool(missing_done),
        "多拍中断": beats_ok == [],
        "state": state_ok == [],
        "参数字段相等": args_ok == [],
        "参数字段不等": bool(args_miss),
        "健康": health_ok == [],
        "exec.ok=false 健康红": bool(health_exec_bad),
        "message_fields": isinstance(fields, dict) and fields.get("name") == "lab-analyst",
        "无 subagent 期望跳过": skip_delegation.get("comment") == "未写期望，跳过",
        "无 args 期望跳过": skip_args.get("comment") == "未写期望，跳过",
    }
    for name, ok in checks.items():
        print(f"{'PASS' if ok else 'FAIL'} {name}")
    return 0 if all(checks.values()) else 1


def main() -> int:
    """--self-check 不连外网；--check-dataset 只读比对；都不带参数才跑实验。"""
    if "--self-check" in sys.argv:
        return self_check()
    if "--check-dataset" in sys.argv:
        return check_dataset()
    return run_experiment()


if __name__ == "__main__":
    raise SystemExit(main())
