import test from 'node:test'
import assert from 'node:assert/strict'
import { createFrameParser } from '../src/utils/sseParser.js'

function collect() {
  const events = []
  const parse = createFrameParser((evt) => events.push(evt))
  return { events, parse }
}

test('single frame', () => {
  const { events, parse } = collect()
  assert.equal(parse('data: {"type":"status","message":"hi"}\n\n'), false)
  assert.deepEqual(events, [{ type: 'status', message: 'hi' }])
})

test('two frames in one chunk', () => {
  const { events, parse } = collect()
  parse(
    'data: {"type":"status","message":"a"}\n\n' +
      'data: {"type":"token","content":"b"}\n\n',
  )
  assert.equal(events.length, 2)
})

test('frame split across chunks', () => {
  const { events, parse } = collect()
  parse('data: {"type":"tok')
  assert.equal(events.length, 0)
  parse('en","content":"a"}\n\n')
  assert.deepEqual(events, [{ type: 'token', content: 'a' }])
})

test('CRLF frame', () => {
  const { events, parse } = collect()
  parse('data: {"type":"status"}\r\n\r\n')
  assert.deepEqual(events, [{ type: 'status' }])
})

test('CR only frame', () => {
  const { events, parse } = collect()
  parse('data: {"type":"status"}\r\r')
  assert.deepEqual(events, [{ type: 'status' }])
})

test('CRLF delimiter split across chunks', () => {
  const { events, parse } = collect()
  parse('data: {"type":"status"}\r')
  parse('\n\r\n')
  assert.deepEqual(events, [{ type: 'status' }])
})

test('multi-line data', () => {
  const { events, parse } = collect()
  parse('data: {"type":"token",\ndata: "content":"a"}\n\n')
  assert.deepEqual(events, [{ type: 'token', content: 'a' }])
})

test('multi-line data with CRLF split across chunks', () => {
  const { events, parse } = collect()
  parse('data: {"type":"token",\r')
  parse('\ndata: "content":"a"}\r\n\r\n')
  assert.deepEqual(events, [{ type: 'token', content: 'a' }])
})

test('comments and event lines are ignored', () => {
  const { events, parse } = collect()
  parse(': keepalive\nevent: message\ndata: {"type":"status"}\n\n')
  assert.deepEqual(events, [{ type: 'status' }])
})

test('empty data is skipped', () => {
  const { events, parse } = collect()
  parse('data:\n\n')
  assert.equal(events.length, 0)
})

test('invalid JSON is skipped without throwing', () => {
  const { events, parse } = collect()
  assert.doesNotThrow(() => parse('data: not-json\n\n'))
  assert.equal(events.length, 0)
})

test('non-object JSON is skipped', () => {
  const { events, parse } = collect()
  parse('data: null\n\n')
  assert.equal(events.length, 0)
})

test('done terminates and ignores later frames', () => {
  const { events, parse } = collect()
  const terminal = parse(
    'data: {"type":"done","thread_id":"t","interrupted":true}\n\n' +
      'data: {"type":"token","content":"late"}\n\n',
  )
  assert.equal(terminal, true)
  assert.deepEqual(events, [{ type: 'done', thread_id: 't', interrupted: true }])
})

test('error terminates and ignores later frames', () => {
  const { events, parse } = collect()
  const terminal = parse(
    'data: {"type":"error","error_code":"THREAD_BUSY"}\n\n' +
      'data: {"type":"token","content":"late"}\n\n',
  )
  assert.equal(terminal, true)
  assert.deepEqual(events, [{ type: 'error', error_code: 'THREAD_BUSY' }])
})

test('after terminal, later chunks are ignored', () => {
  const { events, parse } = collect()
  parse('data: {"type":"error","error_code":"THREAD_BUSY"}\n\n')
  assert.equal(parse('data: {"type":"token","content":"late"}\n\n'), true)
  assert.equal(events.length, 1)
})

test('trailing partial frame waits for next chunk', () => {
  const { events, parse } = collect()
  parse('data: {"type":"status"}')
  assert.equal(events.length, 0)
  parse('\n\n')
  assert.equal(events.length, 1)
})

test('callback exception propagates', () => {
  const parse = createFrameParser(() => {
    throw new Error('boom')
  })
  assert.throws(() => parse('data: {"type":"status"}\n\n'), /boom/)
})

test('empty chunk does nothing', () => {
  const { events, parse } = collect()
  assert.equal(parse(''), false)
  assert.equal(events.length, 0)
})

test('non-string chunk does nothing', () => {
  const { events, parse } = collect()
  assert.doesNotThrow(() => parse(null))
  assert.equal(events.length, 0)
})
