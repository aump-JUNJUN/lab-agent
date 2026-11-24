/**
 * SSE 帧解析：只把字节流转成事件对象。
 * 不 fetch、不 toast、不判断 interrupted / ChatPhase。
 *
 * lab-agent 的 _sse_line 只发 data: 行，以空行结束帧。
 * 解析器仍忽略 event: / id: / 注释行，避免未来加字段时崩。
 *
 * createFrameParser(onEvent) → parse(chunk)
 *   false：还没有终止帧
 *   true ：已回调 done/error，后续 chunk 忽略
 * 专管「流文本 → {type, ...} 事件」，给 streamSSE / chatStreamApi / resumeChatApi 共用。
 */

const TERMINAL_TYPES = new Set(['done', 'error'])
// 空行分帧：整段 CRLF/LF/CR，避免 (?:\r\n|\r|\n){2} 把单个 \r\n 当成两次换行、
// 从而把「多行 data:」误拆成两帧。
const FRAME_SEP = /\r\n\r\n|\n\n|\r\r/
const LINE_SEP = /\r\n|\r|\n/

export function createFrameParser(onEvent) {
  let buffer = ''
  let terminated = false

  function emit(frame) {
    const data = frame
      .split(LINE_SEP)
      .filter((line) => line.startsWith('data:'))
      .map((line) => {
        const value = line.slice(5)
        // SSE 规范：字段值开头的一个空格要去掉
        return value.startsWith(' ') ? value.slice(1) : value
      })
      .join('\n')

    if (!data.trim()) return false

    let evt
    try {
      evt = JSON.parse(data)
    } catch {
      return false
    }
    if (!evt || typeof evt !== 'object') return false

    onEvent(evt)
    return TERMINAL_TYPES.has(evt.type)
  }

  return (chunk) => {
    if (terminated) return true
    if (typeof chunk !== 'string' || !chunk) return false

    buffer += chunk
    const frames = buffer.split(FRAME_SEP)
    // 最后一个可能是不完整帧，留到下一次
    buffer = frames.pop() || ''

    for (const frame of frames) {
      if (emit(frame)) {
        terminated = true
        return true
      }
    }
    return false
  }
}
