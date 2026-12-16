# Web console: single sign-on from another system

The office web console (`/web/`) has its own login (user login + PIN, the same accounts and the same
guessing limits as the scanner app). It always works on its own.

Optionally, another system the company already logs into (an intranet, an attendance system, a portal) can
send its users straight into the console without a second login. That system is the **issuer**. It signs a
short-lived one-time pass and redirects the browser to Stowmesh; Stowmesh checks the pass and opens a web
session for the matching Stowmesh user. Nothing in Stowmesh depends on the issuer: without the settings
below the feature is off.

## Settings (Stowmesh server environment)

| Variable | Meaning |
|---|---|
| `STOWMESH_SSO_SECRET` | Shared secret, at least 32 bytes, random. Same value in the issuer's configuration. Never in a repository. |
| `STOWMESH_SSO_ISSUER` | Expected `iss` claim, e.g. `intranet`. Passes from any other issuer are refused. |
| `STOWMESH_SSO_LOGIN_URL` | Optional. Where the issuer starts the flow; the login page then shows a button leading there. |
| `STOWMESH_SSO_BUTTON` | Optional. Text of that button, e.g. `Log in via the intranet`. |

## The pass

A JSON Web Token (RFC 7519) signed with **HS256** and `STOWMESH_SSO_SECRET`. Any other `alg` is refused.

| Claim | Required | Value |
|---|---|---|
| `iss` | yes | Equal to `STOWMESH_SSO_ISSUER` |
| `aud` | yes | `stowmesh` |
| `sub` | yes | The user's e-mail address, lower case |
| `name` | no | Display name (shown only in the log) |
| `iat` | yes | Issued at, Unix seconds |
| `exp` | yes | Expiry, Unix seconds; at most 120 s after `iat` (60 s recommended) |
| `jti` | yes | Random id, at least 16 random bytes (e.g. 32 hex characters); a pass is accepted once |

## The flow

1. The user, logged into the issuer, clicks its "Warehouse" link.
2. The issuer builds the pass and answers `302` to
   `https://<stowmesh>/web/sso?token=<JWT>` (optionally `&next=/web/...`, a path inside the console).
3. Stowmesh verifies the signature, `iss`, `aud`, `iat`/`exp` (30 s clock skew allowed) and that `jti` was
   not used before, then looks up the active Stowmesh user whose `email` equals `sub` (case-insensitive).
4. The user must hold the role `office` or `supervisor`. Otherwise, or if no user matches, the console
   shows the reason and the normal login form; nothing is created automatically.
5. On success Stowmesh sets its own session cookie and redirects to `next` (or `/web/`). The issuer's
   session and the console session are independent: logging out of one does not log out of the other.

Every accepted and refused pass is written to `event_log` (`web_login`, `web_login_refused`) with the issuer
and the reason; the token itself is never logged.

## Issuer side, minimal example (PHP)

```php
function b64url(string $s): string { return rtrim(strtr(base64_encode($s), '+/', '-_'), '='); }

$now = time();
$head = b64url(json_encode(['alg' => 'HS256', 'typ' => 'JWT']));
$body = b64url(json_encode([
    'iss' => 'intranet', 'aud' => 'stowmesh', 'sub' => strtolower($user['email']),
    'name' => $user['name'], 'iat' => $now, 'exp' => $now + 60, 'jti' => bin2hex(random_bytes(16)),
]));
$sig = b64url(hash_hmac('sha256', "$head.$body", $secret, true));
header('Location: https://warehouse.example.com/web/sso?token=' . "$head.$body.$sig", true, 302);
```

Show the link only to people who should use the console; Stowmesh checks the role anyway.
