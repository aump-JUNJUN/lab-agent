import test, { beforeEach } from 'node:test'
import assert from 'node:assert/strict'
import {
  chatKeys,
  loadMessages,
  saveMessages,
  loadThreadId,
  saveThreadId,
  clearChatSession,
} from '../src/utils/chatThread.js'

function makeStorage() {
  const data = new Map()
  return {
    getItem(key) {
      return data.has(key) ? data.get(key) : null
    },
    setItem(key, value) {
      data.set(key, String(value))
    },
    removeItem(key) {
      data.delete(key)
    },
  }
}

beforeEach(() => {
  globalThis.sessionStorage = makeStorage()
})

const A = { role: 'student', id: 1 }
const B = { role: 'student', id: 2 }

test('key format', () => {
  assert.deepEqual(chatKeys(A), {
    messages: 'ai-chat-messages:v1:student:1',
    thread: 'ai-chat-thread:v1:student:1',
  })
})

test('no user is no-op', () => {
  assert.equal(chatKeys(null), null)
  assert.equal(loadThreadId(null), null)
  assert.deepEqual(loadMessages(null, [{ role: 'user', content: 'fb' }]), [
    { role: 'user', content: 'fb' },
  ])
  assert.doesNotThrow(() => saveThreadId(null, 't_abc123'))
  assert.doesNotThrow(() => saveMessages(null, [{ role: 'user', content: 'x' }]))
  assert.doesNotThrow(() => clearChatSession(null))
})

test('thread round-trip', () => {
  saveThreadId(A, 't_abc123')
  assert.equal(loadThreadId(A), 't_abc123')
})

test('invalid thread is not saved', () => {
  saveThreadId(A, 'bad thread!')
  assert.equal(loadThreadId(A), null)
  saveThreadId(A, 't_ok')
  saveThreadId(A, 'bad thread!')
  // 非法值不保存、也不删除旧值
  assert.equal(loadThreadId(A), 't_ok')
})

test('messages keep only role/content', () => {
  saveMessages(A, [
    { role: 'user', content: '你好', status: 'x' },
    { role: 'assistant', content: '' },
    { role: 'system', content: 'ignore' },
  ])
  assert.deepEqual(loadMessages(A), [{ role: 'user', content: '你好' }])
})

test('empty content is not persisted', () => {
  saveMessages(A, [
    { role: 'user', content: '   ' },
    { role: 'assistant', content: '' },
  ])
  assert.deepEqual(loadMessages(A, [{ role: 'user', content: 'fallback' }]), [
    { role: 'user', content: 'fallback' },
  ])
})

test('legacy messages cache is readable', () => {
  const keys = chatKeys(A)
  sessionStorage.setItem(
    keys.messages,
    JSON.stringify([{ role: 'user', content: '旧缓存' }]),
  )
  assert.deepEqual(loadMessages(A), [{ role: 'user', content: '旧缓存' }])
})

test('corrupt json returns fallback', () => {
  const keys = chatKeys(A)
  sessionStorage.setItem(keys.messages, '{not-json')
  assert.deepEqual(loadMessages(A, [{ role: 'assistant', content: 'fb' }]), [
    { role: 'assistant', content: 'fb' },
  ])
})

test('non-array cache returns fallback', () => {
  const keys = chatKeys(A)
  sessionStorage.setItem(keys.messages, JSON.stringify({ role: 'user' }))
  assert.deepEqual(loadMessages(A, []), [])
})

test('illegal roles filtered', () => {
  saveMessages(A, [
    { role: 'user', content: 'ok' },
    { role: 'tool', content: 'no' },
    { role: 'assistant', content: 'yes' },
  ])
  assert.deepEqual(loadMessages(A), [
    { role: 'user', content: 'ok' },
    { role: 'assistant', content: 'yes' },
  ])
})

test('clear A does not clear B', () => {
  saveThreadId(A, 't_a')
  saveThreadId(B, 't_b')
  saveMessages(A, [{ role: 'user', content: 'a' }])
  saveMessages(B, [{ role: 'user', content: 'b' }])
  clearChatSession(A)
  assert.equal(loadThreadId(A), null)
  assert.deepEqual(loadMessages(A), [])
  assert.equal(loadThreadId(B), 't_b')
  assert.deepEqual(loadMessages(B), [{ role: 'user', content: 'b' }])
})

test('storage failure does not throw', () => {
  globalThis.sessionStorage = {
    getItem() {
      throw new Error('denied')
    },
    setItem() {
      throw new Error('denied')
    },
    removeItem() {
      throw new Error('denied')
    },
  }
  assert.equal(loadThreadId(A), null)
  assert.deepEqual(loadMessages(A, [{ role: 'assistant', content: 'fallback' }]), [
    { role: 'assistant', content: 'fallback' },
  ])
  assert.doesNotThrow(() => saveThreadId(A, 't_abc123'))
  assert.doesNotThrow(() => saveMessages(A, [{ role: 'user', content: 'x' }]))
  assert.doesNotThrow(() => clearChatSession(A))
})

test('missing storage does not throw', () => {
  globalThis.sessionStorage = undefined
  assert.equal(loadThreadId(A), null)
  assert.deepEqual(loadMessages(A, [{ role: 'user', content: 'fb' }]), [
    { role: 'user', content: 'fb' },
  ])
  assert.doesNotThrow(() => saveThreadId(A, 't_abc123'))
  assert.doesNotThrow(() => clearChatSession(A))
})
