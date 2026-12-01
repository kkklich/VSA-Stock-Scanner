import { useEffect, useState } from 'react'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { DeferredSection } from './DeferredSection'

afterEach(() => vi.unstubAllGlobals())

function observer() {
  let notify!: IntersectionObserverCallback
  const disconnect = vi.fn()
  const observe = vi.fn()
  vi.stubGlobal('IntersectionObserver', vi.fn(function (callback: IntersectionObserverCallback) {
    notify = callback
    return { observe, disconnect }
  }))
  return {
    disconnect, observe,
    intersect: (visible: boolean) => act(() => notify(
      [{ isIntersecting: visible }] as IntersectionObserverEntry[], {} as IntersectionObserver,
    )),
  }
}

it('defers requests until visible and preserves edits when scrolling away', () => {
  const viewport = observer()
  const load = vi.fn()
  function Tool() {
    useEffect(() => { load() }, [])
    const [note, setNote] = useState('')
    return <input aria-label="Note" value={note} onChange={event => setNote(event.target.value)} />
  }
  render(<DeferredSection title="Analysis"><Tool /></DeferredSection>)
  expect(load).not.toHaveBeenCalled()
  viewport.intersect(false)
  expect(load).not.toHaveBeenCalled()
  viewport.intersect(true)
  expect(load).toHaveBeenCalledTimes(1)
  fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'keep this' } })
  viewport.intersect(false)
  expect(screen.getByLabelText('Note')).toHaveValue('keep this')
  expect(load).toHaveBeenCalledTimes(1)
  expect(viewport.disconnect).toHaveBeenCalled()
})

it('also opens by keyboard/click without an observer notification', () => {
  observer()
  render(<DeferredSection title="Analysis"><p>Result</p></DeferredSection>)
  fireEvent.click(screen.getByRole('button', { name: 'Analysis' }))
  expect(screen.getByText('Result')).toBeVisible()
})

it('falls back to normal loading when IntersectionObserver is unavailable', async () => {
  vi.stubGlobal('IntersectionObserver', undefined)
  render(<DeferredSection title="Analysis"><p>Result</p></DeferredSection>)
  expect(await screen.findByText('Result')).toBeVisible()
})
