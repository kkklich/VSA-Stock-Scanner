import type { ReactNode } from 'react'
import { act, renderHook, waitFor } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import * as authApi from '../api/authApi'
import { ApiError } from '../api/client'
import { useAuth } from '../hooks/useAuth'
import { clearTokens, getAccessToken, setTokens } from '../lib/authToken'
import { AuthProvider } from './AuthProvider'

vi.mock('../api/authApi', () => ({
  fetchAuthConfig: vi.fn(), fetchMe: vi.fn(), login: vi.fn(), register: vi.fn(),
  logout: vi.fn(), changePassword: vi.fn(),
}))

const config: authApi.AuthConfig = { enabled: true, registrationOpen: true, persistentSessions: true }
const user: authApi.AuthUser = {
  id: 1, email: 'test@example.com', displayName: 'Test', role: 'user', emailVerified: false,
  createdAt: '2026-12-01T10:00:00Z', lastLoginAt: null,
}
const session: authApi.AuthSession = {
  accessToken: 'fresh-access', refreshToken: 'cookie-only', tokenType: 'bearer', expiresIn: 1800, user,
}
const wrapper = ({ children }: { children: ReactNode }) => <AuthProvider>{children}</AuthProvider>

beforeEach(() => {
  localStorage.clear()
  clearTokens()
  vi.resetAllMocks()
  vi.mocked(authApi.fetchAuthConfig).mockResolvedValue(config)
  vi.mocked(authApi.fetchMe).mockResolvedValue(user)
  vi.mocked(authApi.login).mockResolvedValue(session)
  vi.mocked(authApi.register).mockResolvedValue(session)
  vi.mocked(authApi.changePassword).mockResolvedValue(session)
  vi.mocked(authApi.logout).mockResolvedValue({ ok: true })
})

describe('account session provider', () => {
  it('finishes signed out without requesting private account data when no token exists', async () => {
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.user).toBeNull()
    expect(result.current.config).toEqual(config)
    expect(authApi.fetchMe).not.toHaveBeenCalled()
  })

  it('restores a stored session after checking deployment availability', async () => {
    setTokens('stored-access')
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.user).toEqual(user)
    expect(getAccessToken()).toBe('stored-access')
  })

  it('does not request private data when accounts are disabled', async () => {
    setTokens('stored-access')
    vi.mocked(authApi.fetchAuthConfig).mockResolvedValue({ ...config, enabled: false })
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.user).toBeNull()
    expect(result.current.config?.enabled).toBe(false)
    expect(authApi.fetchMe).not.toHaveBeenCalled()
  })

  it('forgets credentials rejected as expired', async () => {
    setTokens('expired-access')
    vi.mocked(authApi.fetchMe).mockRejectedValue(new ApiError(401, 'Expired'))
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.user).toBeNull()
    expect(getAccessToken()).toBe('')
  })

  it.each([new ApiError(503, 'Restarting'), new Error('Offline')])('preserves credentials through a temporary backend failure: %s', async error => {
      setTokens('stored-access')
      vi.mocked(authApi.fetchMe).mockRejectedValue(error)
      const { result } = renderHook(useAuth, { wrapper })
      await waitFor(() => expect(result.current.loading).toBe(false))
      expect(getAccessToken()).toBe('stored-access')
      expect(result.current.user).toBeNull()
  })

  it('restores sessions against a backend whose config endpoint is unavailable', async () => {
    setTokens('stored-access')
    vi.mocked(authApi.fetchAuthConfig).mockRejectedValue(new ApiError(404, 'Not found'))
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.user).toEqual(user))
    expect(result.current.config?.enabled).toBe(true)
  })

  it('adopts a login without persisting the refresh token in browser storage', async () => {
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    await act(() => result.current.signIn(user.email, 'password'))
    expect(authApi.login).toHaveBeenCalledWith(user.email, 'password')
    expect(result.current.user).toEqual(user)
    expect(getAccessToken()).toBe('fresh-access')
    expect(localStorage.getItem('stockpilot:auth:refreshToken')).toBeNull()
  })

  it('passes registration details through and adopts the new account', async () => {
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    await act(() => result.current.signUp(user.email, 'password', 'Test'))
    expect(authApi.register).toHaveBeenCalledWith(user.email, 'password', 'Test')
    expect(result.current.user).toEqual(user)
  })

  it('retains the current session when a password change fails', async () => {
    setTokens('stored-access')
    vi.mocked(authApi.changePassword).mockRejectedValue(new ApiError(400, 'Wrong password'))
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.user).toEqual(user))
    await act(async () => {
      await expect(result.current.changePassword('wrong', 'new-password')).rejects.toThrow('Wrong password')
    })
    expect(getAccessToken()).toBe('stored-access')
    expect(result.current.user).toEqual(user)
  })

  it('adopts replacement credentials after a successful password change', async () => {
    setTokens('stored-access')
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.user).toEqual(user))
    await act(() => result.current.changePassword('old-password', 'new-password'))
    expect(authApi.changePassword).toHaveBeenCalledWith('old-password', 'new-password')
    expect(getAccessToken()).toBe('fresh-access')
    expect(result.current.user).toEqual(user)
  })

  it('signs out locally even when the logout request fails', async () => {
    setTokens('stored-access')
    vi.mocked(authApi.logout).mockRejectedValue(new Error('Offline'))
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.user).toEqual(user))
    await act(async () => result.current.signOut())
    expect(result.current.user).toBeNull()
    expect(getAccessToken()).toBe('')
    expect(authApi.logout).toHaveBeenCalledOnce()
  })

  it('follows token invalidation from the shared API client', async () => {
    setTokens('stored-access')
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.user).toEqual(user))
    act(() => clearTokens())
    expect(result.current.user).toBeNull()
  })

  it('propagates rejected logins without adopting credentials', async () => {
    vi.mocked(authApi.login).mockRejectedValue(new ApiError(401, 'Bad credentials'))
    const { result } = renderHook(useAuth, { wrapper })
    await waitFor(() => expect(result.current.loading).toBe(false))
    await act(async () => {
      await expect(result.current.signIn(user.email, 'wrong')).rejects.toThrow('Bad credentials')
    })
    expect(getAccessToken()).toBe('')
    expect(result.current.user).toBeNull()
  })
})
