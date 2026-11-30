import { useState, type FormEvent } from 'react'

import { send } from '../api'
import { BarChart } from '../icons'

/** The username inside the server log's link, to show whose password is chosen (the server checks the link). */
function linked(link: string): string | undefined {
  try {
    return JSON.parse(atob(link.split('.')[0].replace(/-/g, '+').replace(/_/g, '/'))).username
  } catch {
    return undefined
  }
}

/** Sign in with username and password; admins make the accounts, nobody registers. With ?invite=…
 *  (the link an ADMIN_USERS admin finds in the server log) choose the first password. `problem`
 *  is set when the server did not answer. */
export function SignIn({ problem }: { problem?: string }) {
  const [link] = useState(() => new URLSearchParams(location.search).get('invite'))
  const [username, setUsername] = useState(() => (link && linked(link)) || '')
  const [password, setPassword] = useState('')
  const [repeat, setRepeat] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string>()

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (link && password !== repeat) return setError('The two passwords differ.')
    setBusy(true)
    setError(undefined)
    try {
      if (link) await send('POST', '/auth/password', { link, password })
      else await send('POST', '/auth/signin', { username, password })
      history.replaceState(null, '', '/' + location.hash) // drop ?invite=…
      location.reload()
    } catch (err) {
      setError((err as Error).message)
      setBusy(false)
    }
  }

  return (
    <main className="signin">
      <div className="signin-card">
        <span className="brand-mark" aria-hidden="true">
          <BarChart size={20} />
        </span>
        <div className="signin-head">
          <h1>DAX Executive Pay</h1>
          <p>{problem ? 'The server did not answer.' : link ? 'Choose your password.' : 'Sign in to open the dashboard.'}</p>
        </div>
        {problem ? (
          <>
            <p role="alert" className="callout">
              {problem}
            </p>
            <button type="button" className="button signin-button" onClick={() => location.reload()}>
              Try again
            </button>
          </>
        ) : (
          <form className="signin-form" onSubmit={submit}>
            {(!link || username) && (
              <label className="field">
                <span>Username</span>
                <input
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  required
                  readOnly={!!link}
                  autoFocus={!link}
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                />
              </label>
            )}
            <label className="field">
              <span>{link ? 'Password, at least 8 characters' : 'Password'}</span>
              <input
                type="password"
                autoComplete={link ? 'new-password' : 'current-password'}
                required
                minLength={link ? 8 : undefined}
                autoFocus={!!link}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
            </label>
            {link && (
              <label className="field">
                <span>Repeat password</span>
                <input type="password" autoComplete="new-password" required value={repeat} onChange={(e) => setRepeat(e.target.value)} />
              </label>
            )}
            {link && !username && (
              <p role="alert" className="callout">
                This link looks cut off: copy the whole link, from https:// to its last character.
              </p>
            )}
            {error && (
              <p role="alert" className="callout">
                {error}
              </p>
            )}
            <button type="submit" className="button primary signin-button" disabled={busy}>
              {busy ? 'One moment…' : link ? 'Save password and sign in' : 'Sign in'}
            </button>
          </form>
        )}
        <div className="signin-note">
          <p>{link ? 'The link works once.' : 'No account yet, or forgot your password? Write to Lino or Erin.'}</p>
          <p>Board pay of DAX and MDAX firms, for the Chair of Financial Accounting, TUM.</p>
        </div>
      </div>
    </main>
  )
}
