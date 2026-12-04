import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { AuthContext, type AuthContextValue } from '../hooks/useAuth'
import { LoginPage } from './LoginPage'

function session(overrides: Partial<AuthContextValue> = {}): AuthContextValue {
  return {
    user: null, loading: false,
    config: { enabled: true, registrationOpen: true, persistentSessions: true },
    signIn: vi.fn().mockResolvedValue(undefined), signUp: vi.fn().mockResolvedValue(undefined),
    signOut: vi.fn(), changePassword: vi.fn().mockResolvedValue(undefined), ...overrides,
  }
}

function show(auth: AuthContextValue) {
  return render(<AuthContext.Provider value={auth}>
    <MemoryRouter initialEntries={[{ pathname: '/login', state: { from: '/portfolio' } }]}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/portfolio" element={<h1>My portfolio</h1>} />
      </Routes>
    </MemoryRouter>
  </AuthContext.Provider>)
}

// Registration includes the password requirements in the field's label.
const passwordInput = () => screen.getByLabelText(/^Password/)
const submit = () => within(passwordInput().closest('form')!).getByRole('button')

describe('sign-in and registration page', () => {
  it('submits sign-in details and prevents repeat submissions while waiting', async () => {
    const user = userEvent.setup()
    let finish!: () => void
    const auth = session({ signIn: vi.fn(() => new Promise<void>(resolve => { finish = resolve })) })
    show(auth)
    await user.type(screen.getByLabelText('E-mail'), 'person@example.com')
    await user.type(screen.getByLabelText('Password'), 'password')
    await user.click(submit())
    expect(submit()).toBeDisabled()
    await user.click(submit())
    expect(auth.signIn).toHaveBeenCalledOnce()
    expect(auth.signIn).toHaveBeenCalledWith('person@example.com', 'password')
    await act(async () => finish())
    expect(submit()).toBeEnabled()
  })

  it('shows a translated login error and clears it when switching to registration', async () => {
    const user = userEvent.setup()
    const auth = session({ signIn: vi.fn().mockRejectedValue(new ApiError(401, 'Raw error', 'bad_credentials')) })
    show(auth)
    await user.type(screen.getByLabelText('E-mail'), 'person@example.com')
    await user.type(screen.getByLabelText('Password'), 'wrong')
    await user.click(submit())
    expect(await screen.findByRole('alert')).toHaveTextContent('E-mail or password is incorrect.')
    expect(submit()).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Create account' }))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.getByLabelText(/Display name/)).toBeVisible()
  })

  it('registers without forcing an optional display name', async () => {
    const user = userEvent.setup()
    const auth = session()
    show(auth)
    await user.click(screen.getByRole('button', { name: 'Create account' }))
    await user.type(screen.getByLabelText('E-mail'), 'person@example.com')
    await user.type(passwordInput(), 'long-password')
    await user.click(submit())
    expect(auth.signUp).toHaveBeenCalledWith('person@example.com', 'long-password', undefined)
    expect(auth.signIn).not.toHaveBeenCalled()
  })

  it('hides account forms when the deployment cannot store accounts', () => {
    show(session({ config: { enabled: false, registrationOpen: true, persistentSessions: false } }))
    expect(screen.getByText(/Accounts are not available on this deployment/)).toBeVisible()
    expect(screen.queryByLabelText('E-mail')).not.toBeInTheDocument()
  })

  it('keeps sign-in available while registration is closed', () => {
    show(session({ config: { enabled: true, registrationOpen: false, persistentSessions: true } }))
    expect(screen.getByRole('button', { name: 'Create account' })).toBeDisabled()
    expect(submit()).toBeEnabled()
  })

  it('returns an authenticated visitor to the page that requested sign-in', async () => {
    show(session({ user: {
      id: 1, email: 'person@example.com', displayName: 'Test', role: 'user',
      emailVerified: false, createdAt: '2026-12-01', lastLoginAt: null,
    } }))
    expect(await screen.findByRole('heading', { name: 'My portfolio' })).toBeVisible()
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument()
  })
})
