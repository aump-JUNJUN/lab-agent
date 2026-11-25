import test from 'node:test'
import assert from 'node:assert/strict'
import {
  ChatPhase,
  createChatState,
  reduce,
  cardFromInterrupt,
  stateFromResponse,
  canApprove,
  canReject,
  isInputLocked,
  RESUME_MESSAGE_MAX,
  buildResumeDecision,
} from '../src/utils/chatState.js'
import * as frames from './fixtures/l3Frames.js'
import {
  interruptCreate,
  interruptMissingFields,
  doneInterrupted,
  doneCompleted,
  stateInterrupted,
  stateEmpty,
  stateExpired,
  stateAgentDisabled,
  stateWriteChannelNotReady,
  stateInvalidThread,
  stateCheckpointerUnavailable,
} from './fixtures/l3Frames.js'

test('interrupt fixture keeps public shape', () => {
  assert.deepEqual(Object.keys(frames.interruptCreate).sort(), [
    'allowed_decisions',
    'interrupt_type',
    'summary',
    'type',
  ])
})

test('done fixture keeps public shape', () => {
  assert.deepEqual(Object.keys(frames.doneInterrupted).sort(), [
    'interrupted',
    'thread_id',
    'type',
  ])
})

test('state fixture keeps public data shape', () => {
  assert.deepEqual(Object.keys(frames.stateInterrupted.data).sort(), [
    'allowed_decisions',
    'expired',
    'expires_at',
    'interrupt_type',
    'interrupted',
    'summary',
    'thread_id',
  ])
})

test('initial state is idle without card', () => {
  const state = createChatState()
  assert.equal(state.phase, ChatPhase.IDLE)
  assert.equal(state.card, null)
  assert.equal(state.errorCode, null)
})

test('send -> streaming', () => {
  const state = reduce(createChatState(), { type: 'send' })
  assert.equal(state.phase, ChatPhase.STREAMING)
  assert.equal(state.errorCode, null)
})

test('interrupt -> awaiting with card', () => {
  const state = reduce(createChatState(), interruptCreate)
  assert.equal(state.phase, ChatPhase.AWAITING)
  assert.equal(state.card.interruptType, 'reservation_create')
  assert.equal(state.card.summary, interruptCreate.summary)
  assert.deepEqual(state.card.allowedDecisions, ['approve', 'reject'])
  assert.equal(state.card.expiresAt, null)
  assert.equal(state.card.expired, false)
  assert.equal(state.card.busy, false)
})

test('interrupt filters edit', () => {
  const state = reduce(createChatState(), {
    type: 'interrupt',
    interrupt_type: 'reservation_create',
    summary: 'x',
    allowed_decisions: ['approve', 'edit'],
  })
  assert.deepEqual(state.card.allowedDecisions, ['approve'])
})

test('interrupt dedupes decisions', () => {
  const state = reduce(createChatState(), {
    type: 'interrupt',
    interrupt_type: 'reservation_create',
    summary: 'x',
    allowed_decisions: ['approve', 'approve'],
  })
  assert.deepEqual(state.card.allowedDecisions, ['approve'])
})

test('missing_fields filters empty and non-string', () => {
  const state = reduce(createChatState(), {
    ...interruptMissingFields,
    missing_fields: ['date', '', '  ', 3, null, 'people_count'],
  })
  assert.deepEqual(state.card.missingFields, ['date', 'people_count'])
})

test('done(true) keeps card and clears busy', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'resume_start' })
  state = reduce(state, doneInterrupted)
  assert.equal(state.phase, ChatPhase.AWAITING)
  assert.equal(state.card.busy, false)
})

test('done(true) without card is awaiting pending sync', () => {
  const state = reduce(createChatState(), doneInterrupted)
  assert.equal(state.phase, ChatPhase.AWAITING)
  assert.equal(state.card, null)
})

test('done(false) clears card', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, doneCompleted)
  assert.equal(state.phase, ChatPhase.IDLE)
  assert.equal(state.card, null)
})

test('resume_start marks busy', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'resume_start' })
  assert.equal(state.phase, ChatPhase.RESUMING)
  assert.equal(state.card.busy, true)
})

test('resume_failed with card returns awaiting', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'resume_start' })
  state = reduce(state, { type: 'resume_failed', code: 'THREAD_BUSY' })
  assert.equal(state.phase, ChatPhase.AWAITING)
  assert.equal(state.card.busy, false)
  assert.equal(state.errorCode, 'THREAD_BUSY')
})

test('resume_failed without card goes error', () => {
  const state = reduce(createChatState(), {
    type: 'resume_failed',
    code: 'THREAD_BUSY',
  })
  assert.equal(state.phase, ChatPhase.ERROR)
  assert.equal(state.card, null)
  assert.equal(state.errorCode, 'THREAD_BUSY')
})

test('expired marks card expired', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'expired' })
  assert.equal(state.phase, ChatPhase.EXPIRED)
  assert.equal(state.card.expired, true)
  assert.equal(state.card.busy, false)
})

test('stale clears card', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'stale' })
  assert.equal(state.phase, ChatPhase.IDLE)
  assert.equal(state.card, null)
})

test('readonly clears card', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'readonly' })
  assert.equal(state.phase, ChatPhase.READONLY)
  assert.equal(state.card, null)
})

test('disabled clears card', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'disabled' })
  assert.equal(state.phase, ChatPhase.DISABLED)
  assert.equal(state.card, null)
})

test('disabled keeps error code for client upgrade', () => {
  const state = reduce(createChatState(), {
    type: 'disabled',
    code: 'CLIENT_UPGRADE_REQUIRED',
  })
  assert.equal(state.phase, ChatPhase.DISABLED)
  assert.equal(state.card, null)
  assert.equal(state.errorCode, 'CLIENT_UPGRADE_REQUIRED')
})

test('disabled without code clears error code', () => {
  const state = reduce(createChatState(), { type: 'disabled' })
  assert.equal(state.phase, ChatPhase.DISABLED)
  assert.equal(state.errorCode, null)
})

test('error clears card', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, { type: 'error', code: 'AGENT_RUNTIME_ERROR' })
  assert.equal(state.phase, ChatPhase.ERROR)
  assert.equal(state.card, null)
  assert.equal(state.errorCode, 'AGENT_RUNTIME_ERROR')
})

test('restore interrupted rebuilds card', () => {
  const state = reduce(createChatState(), {
    type: 'restore',
    payload: stateInterrupted,
  })
  assert.equal(state.phase, ChatPhase.AWAITING)
  assert.equal(state.card.interruptType, 'reservation_create')
  assert.equal(state.card.expiresAt, '2026-11-24T21:15:00+08:00')
})

test('restore expired', () => {
  const state = reduce(createChatState(), {
    type: 'restore',
    payload: stateExpired,
  })
  assert.equal(state.phase, ChatPhase.EXPIRED)
  assert.equal(state.card, null)
})

test('restore empty', () => {
  const state = reduce(createChatState(), {
    type: 'restore',
    payload: stateEmpty,
  })
  assert.equal(state.phase, ChatPhase.IDLE)
  assert.equal(state.card, null)
})

test('restore agent disabled', () => {
  const state = stateFromResponse(stateAgentDisabled)
  assert.equal(state.phase, ChatPhase.DISABLED)
  assert.equal(state.errorCode, 'AGENT_DISABLED')
})

test('restore write channel not ready', () => {
  const state = stateFromResponse(stateWriteChannelNotReady)
  assert.equal(state.phase, ChatPhase.READONLY)
  assert.equal(state.errorCode, 'WRITE_CHANNEL_NOT_READY')
})

test('invalid thread asks caller to clear thread', () => {
  const state = reduce(createChatState(), {
    type: 'restore',
    payload: stateInvalidThread,
  })
  assert.equal(state.phase, ChatPhase.IDLE)
  assert.equal(state.clearThread, true)
  assert.equal(state.errorCode, 'INVALID_THREAD_ID')
})

test('restore checkpointer unavailable', () => {
  const state = stateFromResponse(stateCheckpointerUnavailable)
  assert.equal(state.phase, ChatPhase.ERROR)
  assert.equal(state.errorCode, 'CHECKPOINTER_UNAVAILABLE')
})

test('restore non-business payload', () => {
  assert.deepEqual(stateFromResponse(null), {
    phase: ChatPhase.ERROR,
    card: null,
    errorCode: 'STATE_UNAVAILABLE',
  })
  assert.deepEqual(stateFromResponse({}), {
    phase: ChatPhase.ERROR,
    card: null,
    errorCode: 'STATE_UNAVAILABLE',
  })
})

test('action guards', () => {
  const card = cardFromInterrupt(interruptCreate)
  assert.equal(canApprove(card), true)
  assert.equal(canReject(card), true)
  assert.equal(canApprove({ ...card, busy: true }), false)
  assert.equal(canApprove({ ...card, expired: true }), false)
  assert.equal(canApprove({ ...card, allowedDecisions: ['reject'] }), false)
  assert.equal(canReject({ ...card, busy: true }), false)
  assert.equal(canReject({ ...card, expired: true }), false)
  // 拒绝是兜底：即使 allowed 只有 approve，仍可拒
  assert.equal(canReject({ ...card, allowedDecisions: ['approve'] }), true)
  assert.equal(isInputLocked(ChatPhase.AWAITING, false), true)
  assert.equal(isInputLocked(ChatPhase.STREAMING, false), true)
  assert.equal(isInputLocked(ChatPhase.RESUMING, false), true)
  assert.equal(isInputLocked(ChatPhase.DISABLED, false), true)
  assert.equal(isInputLocked(ChatPhase.IDLE, true), true)
  assert.equal(isInputLocked(ChatPhase.IDLE, false), false)
  assert.equal(isInputLocked(ChatPhase.EXPIRED, false), false)
  assert.equal(isInputLocked(ChatPhase.READONLY, false), false)
  assert.equal(isInputLocked(ChatPhase.ERROR, false), false)
})

test('second interrupt replaces previous card', () => {
  let state = reduce(createChatState(), interruptCreate)
  state = reduce(state, {
    type: 'interrupt',
    interrupt_type: 'reservation_cancel',
    summary: '确认取消吗？',
    allowed_decisions: ['approve', 'reject'],
  })
  assert.equal(state.card.interruptType, 'reservation_cancel')
  assert.equal(state.card.summary, '确认取消吗？')
})

test('approve never carries message', () => {
  assert.deepEqual(buildResumeDecision('approve', 'x'), { type: 'approve' })
})

test('reject with empty message omits field', () => {
  assert.deepEqual(buildResumeDecision('reject', '   '), { type: 'reject' })
})

test('reject trims message', () => {
  assert.deepEqual(buildResumeDecision('reject', '  改成 3 人  '), {
    type: 'reject',
    message: '改成 3 人',
  })
})

test('reject over limit is rejected', () => {
  assert.equal(buildResumeDecision('reject', 'x'.repeat(RESUME_MESSAGE_MAX + 1)), null)
})

test('unknown decision type is rejected', () => {
  assert.equal(buildResumeDecision('edit'), null)
  assert.equal(buildResumeDecision('other'), null)
})
