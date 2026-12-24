# Login and Admin API

Base URL: `http://localhost:8000`. Machine-readable version: `/openapi.json`.

## Rules for every request

- Send `credentials: "include"`. The session is an HttpOnly cookie that JavaScript cannot read, so there is no token to store.
- Open the frontend at `http://localhost:5173`, not `127.0.0.1:5173`. The cookie is not shared between the two names.
- Errors always look like `{"detail": {"code": "...", "message": "..."}}`, except form validation errors (422), where `detail` is a list. Choose the Tamil/English text by `code`.

```js
const api = (path, options = {}) =>
  fetch(`http://localhost:8000${path}`, {
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    ...options,
  });
```

| Status | `code` | What to show |
|---|---|---|
| 401 | `NOT_AUTHENTICATED` | Login page |
| 401 | `BAD_CREDENTIALS` | "Wrong username or password" on the same form |
| 403 | `PASSWORD_CHANGE_REQUIRED` | Change-password page |
| 403 | `WRONG_ROLE` | "Not allowed for your role" |
| 403 | `BAD_ORIGIN` | Setup problem: add the page's address to `KAVALAN_FRONTEND_ORIGINS` |
| 423 | `SESSION_LOCKED` | Lock screen; keep the page state behind it |
| 429 | `TOO_MANY_ATTEMPTS` | "Try again in 15 minutes" |

## Session

| Endpoint | Body | Returns |
|---|---|---|
| `POST /auth/login` | `{username, password}` | Session |
| `GET /auth/me` | | Session (200 even when locked) |
| `POST /auth/lock` | | 204 |
| `POST /auth/unlock` | `{password}` | Session |
| `POST /auth/logout` | | 204 |
| `POST /auth/change-password` | `{current_password, new_password}` | 204 |

Session:

```json
{"username": "officer1", "full_name": "Test IO", "role": "IO", "locked": false,
 "seconds_until_lock": 1800, "must_change_password": false}
```

- Call `GET /auth/me` when the app loads and about once a minute. It does not reset the inactivity timer. **Any other protected call does**, so never poll anything else in the background.
- `role` is `IO` or `ADMIN`. Use it to choose the menu; the server enforces the real check.
- New passwords need at least 12 characters and at most 72 bytes. A Tamil letter is 3 bytes or more, so 72 bytes is about 24 Tamil characters.

## Admin only (an IO gets 403)

| Endpoint | Body or query | Returns |
|---|---|---|
| `GET /admin/users` | | List of users |
| `POST /admin/users` | `{username, full_name, role, password, inactivity_lock_minutes?}` | 201, user. 409 `USERNAME_TAKEN` |
| `PATCH /admin/users/{id}` | any of `{full_name, is_active, inactivity_lock_minutes}` | User. 409 `CANNOT_DEACTIVATE_SELF` |
| `POST /admin/users/{id}/reset-password` | `{password}` | 204 |
| `GET /admin/audit` | `?action=&outcome=&user_id=&before_id=&limit=` | Rows, newest first |
| `GET /admin/audit/verify` | | `{is_valid, rows_checked, first_bad_id, head_hash}` |
| `GET /admin/audit/export` | | CSV download |

- Passwords set by an Admin are temporary: the user must replace them at first login.
- Usernames: 3-64 characters, lowercase letters, digits, `.`, `_`, `-`, starting with a letter or digit.
- Next audit page: pass the last `id` you received as `before_id`.
- Every `GET /admin/audit` call writes an `AUDIT_VIEW` row, so load it on demand, not on a timer.

## IO only (Admin gets 403)

`/cases` and `/fs/browse`: see [API_CASES.md](API_CASES.md). Chat: see [API_CHAT.md](API_CHAT.md).

Documents and templates are in [API_DOCS.md](API_DOCS.md).
