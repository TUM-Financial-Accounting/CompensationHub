import { useState, type FormEvent } from 'react'

import { send, useApi, type Account } from '../api'
import { Async, PageHead, Panel } from '../ui'

const day = (iso: string) => new Date(iso).toLocaleDateString('en-GB', { dateStyle: 'medium' })
const BLANK = { username: '', name: '', password: '', admin: false }

/** Who signs in to this site and what to send them. */
interface Details { name: string; username: string; password: string }

/** Admins: make accounts (username, password, role), set a new password for a forgotten one,
 *  change roles, remove accounts. The app sends no email: the admin sends the details themselves. */
export function AccountsView() {
  const [visit, setVisit] = useState(Date.now) // a new query after each change skips useApi's cache
  const state = useApi<Account[]>(`/auth/accounts?visit=${visit}`)
  const [form, setForm] = useState(BLANK)
  const [details, setDetails] = useState<Details>()
  const [error, setError] = useState<string>()

  const act = async (what: string, run: () => Promise<unknown>) => {
    setError(undefined)
    try {
      await run()
      setVisit((v) => v + 1)
      return true
    } catch (e) {
      setError(`${what}: ${(e as Error).message}`)
      return false
    }
  }
  const at = (a: Account) => `/auth/accounts/${encodeURIComponent(a.username)}`

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    if (!(await act('Not made', () => send('POST', '/auth/accounts', form)))) return
    const username = form.username.trim().toLowerCase()
    setDetails({ name: form.name.trim() || username, username, password: form.password })
    setForm(BLANK)
  }
  const newPassword = async (a: Account) => {
    const password = prompt(`New password for ${a.name}, at least 8 characters. They are signed out and need the new one.`)
    if (password && (await act('Password not changed', () => send('PATCH', at(a), { password }))))
      setDetails({ name: a.name, username: a.username, password })
  }
  const setRole = (a: Account) => act('Role not changed', () => send('PATCH', at(a), { admin: !a.admin }))
  const remove = (a: Account) =>
    confirm(`Remove ${a.name} (${a.username})? They are signed out within a minute.`) && act('Not removed', () => send('DELETE', at(a)))

  return (
    <>
      <PageHead title="Accounts">
        Everyone who can sign in. Make an account here and send the username and password to the person yourself, by email or chat. For a
        forgotten password, set a new one.
      </PageHead>
      <Panel title="New account" caption="Admins add data, mark feedback as done and manage accounts; users see the dashboard and post feedback.">
        <form className="controls" onSubmit={submit}>
          <label className="field">
            <span>Username</span>
            <input
              required
              maxLength={100}
              pattern="[A-Za-z0-9._@\-]+"
              title="Letters, digits and . _ @ -"
              autoCapitalize="none"
              spellCheck={false}
              value={form.username}
              onChange={(e) => setForm({ ...form, username: e.target.value })}
            />
          </label>
          <label className="field">
            <span>Name, shown on feedback</span>
            <input maxLength={100} placeholder={form.username} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </label>
          <label className="field">
            <span>Password, at least 8 characters</span>
            {/* text, not password: the admin reads it to send it on, and the browser should not save it as theirs */}
            <input
              required
              minLength={8}
              maxLength={200}
              autoComplete="off"
              spellCheck={false}
              value={form.password}
              onChange={(e) => setForm({ ...form, password: e.target.value })}
            />
          </label>
          <label className="field">
            <span>Role</span>
            <select value={form.admin ? 'admin' : 'user'} onChange={(e) => setForm({ ...form, admin: e.target.value === 'admin' })}>
              <option value="user">User</option>
              <option value="admin">Admin</option>
            </select>
          </label>
          <button type="submit" className="button primary">
            Make account
          </button>
        </form>
        {error && (
          <p role="alert" className="error-detail">
            {error}
          </p>
        )}
        {details && <DetailsBox key={details.username + details.password} details={details} />}
      </Panel>
      <Async state={state} height={200}>
        {(accounts) => (
          <Panel title="Accounts" caption="Admins marked “server” are set in ADMIN_USERS and changed only there.">
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Username</th>
                    <th>Status</th>
                    <th>Since</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {accounts.map((a) => (
                    <tr key={a.username}>
                      <td>
                        {a.name} {a.admin && <span className="badge">{a.fixed ? 'Admin · server' : 'Admin'}</span>}
                      </td>
                      <td>{a.username}</td>
                      <td>{a.active ? 'Active' : 'Link in server log'}</td>
                      <td>{day(a.created)}</td>
                      <td className="account-actions">
                        <button type="button" className="link" onClick={() => newPassword(a)}>
                          New password
                        </button>
                        {!a.fixed && (
                          <button type="button" className="link" onClick={() => setRole(a)}>
                            {a.admin ? 'Make user' : 'Make admin'}
                          </button>
                        )}
                        {!a.fixed && (
                          <button type="button" className="link" onClick={() => remove(a)}>
                            Remove
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </Panel>
        )}
      </Async>
    </>
  )
}

/** The sign-in details to send on; shown once, the server keeps only a hash of the password. */
function DetailsBox({ details }: { details: Details }) {
  const [copied, setCopied] = useState(false)
  const text = `Site: ${location.origin}\nUsername: ${details.username}\nPassword: ${details.password}`
  return (
    <div className="link-box" role="status">
      <p>
        Send these to <strong>{details.name}</strong> yourself. They are shown only now:
      </p>
      <textarea readOnly rows={3} value={text} onFocus={(e) => e.target.select()} aria-label="Sign-in details" />
      <div className="feedback-actions">
        <button type="button" className="button" onClick={() => navigator.clipboard.writeText(text).then(() => setCopied(true))}>
          {copied ? 'Copied' : 'Copy'}
        </button>
      </div>
    </div>
  )
}
