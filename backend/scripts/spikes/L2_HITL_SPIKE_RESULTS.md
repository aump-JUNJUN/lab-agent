# L2.0 HITL Spike 结果

日期：2026-11-19  
结论：**条件 GO**

假写工具 `spike_write` 在确认前不执行。`approve` 只执行一次，`reject` 不执行，`edit` 用新参数执行一次。子 Agent 的中断能被父图接住，父图 `Command(resume=...)` 可以恢复。SQLite 关闭连接、新建 agent 后，同一 `thread_id` 仍处于中断，批准后只执行一次。

产品 Agent、MCP、MySQL、前端都没有改。`requirements-harness.txt` 没有加版本钉死，那是 L2.3 的事。

## 版本

安装 `langgraph-checkpoint-sqlite==3.1.3` 和 `aiosqlite==0.22.1` 时，没有升级已有的 langchain / langgraph。传递依赖多装了 `sqlite-vec==0.1.9`。没有版本冲突。

| 包 | 版本 |
|---|---|
| python | 3.12.16 |
| deepagents | 0.6.12 |
| langchain | 1.5.0 |
| langchain-core | 1.8.1 |
| langchain-openai | 1.6.2 |
| langgraph | 1.2.22 |
| langgraph-checkpoint | 4.3.1 |
| langgraph-checkpoint-sqlite | 3.1.3 |
| aiosqlite | 0.22.1 |

模型用的是 `backend/.env` 里的 `LLM_MODEL`（deepseek-chat），temperature=0。证据在 `spike_l2_hitl.jsonl`，中断样本在 `A2_interrupt.json`。

## SQLite 构造

实际跑通的是显式连接，不是 `from_conn_string`。`from_conn_string` 是异步上下文管理器，关掉 `async with` 就会关连接，不适合“暂停后换一个进程里的 agent”。

```python
import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

conn = await aiosqlite.connect("data/agent/spike_checkpoints.sqlite")
saver = AsyncSqliteSaver(conn)
await saver.setup()
```

重启：`await conn.close()`，再执行上面 5 行，用同一个 `thread_id` 新建 agent，然后 `astream(Command(resume=...))`。`MemorySaver` 只用于进程内用例，不能当成重启可恢复。

## Phase A

| 用例 | 结果 | 证据 |
|---|---|---|
| A1 建图 | 通过 | `MemorySaver` + `interrupt_on` 构建成功 |
| A2 暂停 | 通过 | `calls` 0，`__interrupt__` 存在 |
| A3 approve | 通过 | `calls` 变为 1，参数 `note=spike` |
| A4 再 approve | 通过 | `calls` 仍是 1。图已经结束，第二次没有再写 |
| A5 reject | 通过 | `calls` 仍是 0 |
| A6 edit | 通过 | 只执行了 `note=edited`，旧参数没有执行 |
| A7 无 checkpointer | 通过（失败点在 resume） | 构建不报错。第一次 `astream` 会暂停且 `calls==0`。随后 `Command(resume=...)` 抛 `RuntimeError: Cannot use Command(resume=...) without checkpointer`，`calls` 仍是 0 |
| A8 两个 thread | 通过 | 只恢复 t1，执行的 note 是 t1，t2 没执行 |
| A9 payload | 通过 | 见下方样本 |
| A10 非法 resume | 通过 | `KeyError: 'decisions'`，`calls` 仍是 0 |
| A-R1/A-R2 | 通过 | SQLite 暂停后关连接、重建 agent，approve 后 `calls==1` |

## Phase B

| 用例 | 结果 | 证据 |
|---|---|---|
| B1 clerk 自己配 `interrupt_on` | 通过 | 写工具前暂停，`calls==0` |
| B2 父图 resume | 通过 | `calls==1`，参数 `note=clerk` |
| B3 顶层 `interrupt_on`，clerk 不配 | 通过 | clerk 的 `spike_write` 同样会暂停 |
| B4 只读子 Agent | 通过 | `spike_read` 直接返回，没有 `spike_write` 中断 |
| B5 `per_call` | 通过 | 能建图。payload 是 `ToolApprovalRequest`。resume 用中断 id 做 key 后 `calls==1` |
| B6 子图帧 | 通过 | 见帧形状 |
| B7/B8 SQLite 重启 | 通过 | 重连后 `aget_state().interrupts` 还有 1 条；approve 后 `calls==1` |
| B9 相同 thread_id | 未隔离 | 第二个用户消息进了同一条对话，没有写成另一份状态。`calls` 仍是 0，没有把别人的写放出去 |
| B10 关掉 interrupt | 通过 | 工具直接执行，`calls==1` |

L2.4 选 **clerk 自己的 `interrupt_on`**。顶层继承也能暂停，但范围更宽。只读子 Agent 没有被 clerk 的规则误伤。

## 帧形状（Phase C）

`astream(..., stream_mode=["messages", "values"], subgraphs=True)` 的 chunk 是三元组：`(namespace, mode, data)`。

单 Agent 的中断在父图 `values` 里，`namespace` 是 `()`，`data["__interrupt__"]` 是长度为 1 的元组，元素类型是 `Interrupt`。`count==1`。

子 Agent 会先出现一条 `namespace=('tools:<task 的 tool_call_id>',)`，再出现一条父图 `()`。两条的 `Interrupt.id` 相同。流里看起来像两条，实际是同一次暂停。L2.5 按 `interrupt.id` 去重，只渲染一张确认卡。

C1：`messages` 里能看到工具返回文本。暂停前不一定有助手正文，A2 是空的，B6 有一句 “I'll call the tool as requested.”  
C2：`__interrupt__` 在 `values` chunk 里。  
C3：暂停前已经到达的正文可以先发出去；没有正文就不要干等摘要。  
C4：有 `__interrupt__` 且计数没增加，是 interrupted。没有 `__interrupt__` 且计数变为 1，是正常结束。  
C5：JSONL 和中断样本里只有假的 `reservation_id` / `note`。

## batched payload（A2 实测）

```json
{
  "action_requests": [
    {
      "name": "spike_write",
      "args": {"reservation_id": 1, "note": "spike"},
      "description": "Tool execution requires approval\n\nTool: spike_write\nArgs: {'reservation_id': 1, 'note': 'spike'}"
    }
  ],
  "review_configs": [
    {
      "action_name": "spike_write",
      "allowed_decisions": ["approve", "reject", "edit"]
    }
  ]
}
```

`Interrupt.value` 是普通 dict，不是单独的类实例。字段与预判一致。

resume：

```python
Command(resume={"decisions": [{"type": "approve"}]})
Command(resume={"decisions": [{"type": "reject", "message": "不办了"}]})
Command(resume={"decisions": [{"type": "edit", "edited_action": {"name": "spike_write", "args": {"reservation_id": 1, "note": "edited"}}}]})
```

## per_call payload（B5 实测）

```json
{
  "type": "tool_approval",
  "tool_call_id": "call_...",
  "name": "spike_write",
  "args": {"reservation_id": 1, "note": "clerk"},
  "description": "Tool execution requires approval\n\nTool: spike_write\nArgs: {...}"
}
```

文档里预判的 `Command(resume={"type": "approve"})` 没有用。实测要用中断 id：

```python
Command(resume={interrupt_id: {"type": "approve"}})
```

L2 默认仍用 batched。`per_call` 只是确认可用。同一回合多个写工具是否合成一个 interrupt，这次没测。batched 的 `action_requests` 已经是列表，适配器按列表处理。

## 给后续子层

### L2.3

- 测试用 `MemorySaver`。正式用 `AsyncSqliteSaver`，进程内单例连接。
- 必须 `await saver.setup()`。重启恢复靠同一个文件、同一个 `thread_id`。
- 不传 checkpointer 时，构建成功，第一次运行会暂停但不落盘；`resume` 抛 `RuntimeError`。L2.3 应在启动时直接拒绝缺失的 checkpointer，不要等到用户点确认。
- `thread_id` 必须带用户身份。B9 用同一个 id，第二次消息进了同一条 checkpoint。`checkpoint_ns` / 流里的 `tools:<id>` 不能当用户 key。

### L2.4

- `SubAgent.interrupt_on` 可用，选它，不选顶层继承。
- `allowed_decisions` 里 `approve`、`reject`、`edit` 都可用。
- 只读子 Agent 不会因为 clerk 的规则暂停。
- 写工具放在 clerk 的 `tools` 里。主 Agent 这次没有持有 `spike_write`。

### L2.5

- 帧：`(namespace, "values", {"__interrupt__": (Interrupt, ...)})`。
- 父图 `namespace == ()`。子 Agent 另有一条 `('tools:<task_call_id>',)`，id 相同，要去重。
- batched：读 `value["action_requests"]`，回复 `{"decisions": [...]}`，顺序与列表一致。
- per_call：`value["type"]=="tool_approval"`，回复 `{interrupt_id: {"type": ...}}`。
- `done.interrupted`：本轮 `values` 出现 `__interrupt__`，且被守门的工具没有执行。
- 暂停前的 `messages` 正文先刷给前端；没有正文就直接出确认卡。
- 需要展示的字段只有工具名和业务参数。`description` 可以给确认卡，不要把系统提示或密钥写进 SSE。

## 没有成立的失败

没有出现“批准前已经写入”“approve 写两次”“reject 仍然写入”“子图中断父图接不住”“SQLite 重启后不能恢复”“拿不到 payload”。所以不是 NO-GO。

条件是上面三条实现约定：启动时强制 checkpointer、`thread_id` 带用户、子图中断按 id 去重。`MemorySaver` 的进程内通过不能写成“重启可恢复”。
