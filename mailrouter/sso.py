"""Single sign-on with Microsoft Entra ID (OpenID Connect, authorization code flow with PKCE via msal).

Enabled when MAILROUTER_SSO_CLIENT_ID is set. Only members of the Entra group MAILROUTER_SSO_GROUP (or of the admin
group) may log in; members of MAILROUTER_SSO_ADMIN_GROUP (optional) are administrators. The group IDs come from the
"groups" claim of the ID token – configure it in the app registration under Token configuration → Add groups claim.

Flow (routes in the web package): /auth/login calls start() and keeps the msal flow in the session → Microsoft
sign-in → /auth/callback calls finish(), which redeems the code (msal checks state, nonce, PKCE and the token)
and check_claims() (tenant, group). The web package then maps the identity to a user in users.json
(UserStore.sso_login). All settings come from environment variables, not from settings.json.
"""
from __future__ import annotations

import logging
import os
import warnings
from dataclasses import dataclass, field
from .branding import app_name

log = logging.getLogger(__name__)


class SsoError(Exception):
    """Login refused – the message is shown to the user; username = the account that tried (if known)."""

    def __init__(self, message: str, username: str = ""):
        super().__init__(message)
        self.username = username


@dataclass
class SsoSettings:
    """SSO configuration from the environment; group IDs are stored lower case for comparing."""
    tenant_id: str
    client_id: str
    client_secret: str
    login_group: str
    admin_group: str | None = None
    base_url: str | None = None          # e.g. https://mailrouter.company.com (behind a reverse proxy)

    @classmethod
    def from_env(cls, env=os.environ) -> "SsoSettings | None":
        """None if SSO is not configured; the tenant falls back to the Graph app's MAILROUTER_TENANT_ID."""
        client_id = env.get("MAILROUTER_SSO_CLIENT_ID", "").strip()
        if not client_id:
            return None
        return cls(
            tenant_id=(env.get("MAILROUTER_SSO_TENANT_ID") or env.get("MAILROUTER_TENANT_ID") or "").strip(),
            client_id=client_id,
            client_secret=env.get("MAILROUTER_SSO_CLIENT_SECRET", "").strip(),
            login_group=env.get("MAILROUTER_SSO_GROUP", "").strip().lower(),
            admin_group=(env.get("MAILROUTER_SSO_ADMIN_GROUP", "").strip().lower() or None),
            base_url=(env.get("MAILROUTER_BASE_URL", "").strip().rstrip("/") or None),
        )

    def problems(self) -> list[str]:
        """Missing settings – Microsoft logins are refused (and logged) while this is not empty."""
        missing = [name for name, value in (("MAILROUTER_SSO_TENANT_ID (or MAILROUTER_TENANT_ID)", self.tenant_id),
                                             ("MAILROUTER_SSO_CLIENT_SECRET", self.client_secret),
                                             ("MAILROUTER_SSO_GROUP", self.login_group)) if not value]
        return [f"{m} is not set" for m in missing]


@dataclass
class SsoIdentity:
    """The checked user from the ID token."""
    oid: str                 # Entra object ID – stable, even if the UPN changes
    username: str            # preferred_username (UPN / e-mail)
    name: str
    groups: list[str] = field(default_factory=list)


class SsoClient:
    """Thin wrapper around msal so the web app (and tests) only deal with URLs and identities."""

    def __init__(self, settings: SsoSettings):
        self.settings = settings
        self._app = None

    def _msal(self):
        """The msal app, created on first use (msal is imported only when SSO is used)."""
        if self._app is None:
            import msal
            self._app = msal.ConfidentialClientApplication(
                self.settings.client_id, client_credential=self.settings.client_secret,
                authority=f"https://login.microsoftonline.com/{self.settings.tenant_id}")
        return self._app

    def start(self, redirect_uri: str) -> dict:
        """Returns the msal flow (keep it in the session); flow['auth_uri'] is where the browser goes.
        response_mode stays 'query': with form_post the browser would not send the SameSite=Lax session cookie
        on the cross-site POST back. The flow is protected by state, nonce and PKCE."""
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message=".*form_post.*")
            return self._msal().initiate_auth_code_flow(scopes=[], redirect_uri=redirect_uri,
                                                        prompt="select_account")

    def finish(self, flow: dict, args: dict) -> SsoIdentity:
        """Redeem the code from the callback and check tenant + group membership."""
        try:
            result = self._msal().acquire_token_by_auth_code_flow(flow, args)
        except ValueError as exc:                         # state mismatch, flow reused, …
            raise SsoError("The sign-in could not be completed – please try again.") from exc
        if "error" in result:
            log.warning("SSO sign-in failed: %s – %s", result.get("error"), result.get("error_description"))
            raise SsoError(f"Microsoft sign-in failed: {result.get('error_description') or result.get('error')}")
        return self.check_claims(result.get("id_token_claims") or {})

    def check_claims(self, claims: dict) -> SsoIdentity:
        """Check the ID token claims: own tenant, user id present, member of the login or admin group.
        Raises SsoError with a text for the user. A token with group "overage" (too many groups – Entra then sends
        a link instead of the list) is refused: the membership cannot be checked without another Graph call."""
        s = self.settings
        oid = claims.get("oid") or ""
        username = (claims.get("preferred_username") or claims.get("upn") or claims.get("email") or "").strip()
        if (claims.get("tid") or "").lower() != s.tenant_id.lower():
            raise SsoError("This account belongs to another organisation.", username)
        if not oid or not username:
            raise SsoError("The ID token contains no user ID / user name.")
        if "groups" in (claims.get("_claim_names") or {}) or claims.get("hasgroups"):
            log.error("SSO: user %s is in too many groups for the token – in the app registration set the groups "
                      "claim to 'Groups assigned to the application'", username)
            raise SsoError("Your group memberships could not be checked – please contact the administrator.",
                           username)
        groups = [str(gid).lower() for gid in claims.get("groups") or []]
        if not s.login_group or s.login_group not in groups and not (s.admin_group and s.admin_group in groups):
            log.warning("SSO login refused for %s: not a member of the MailRouter group", username)
            raise SsoError(f"{username} is not allowed to use {app_name()} – ask an administrator to add you "
                           "to the app's group in Entra ID.", username)
        return SsoIdentity(oid=oid.lower(), username=username, name=claims.get("name") or username, groups=groups)

    def is_admin(self, ident: SsoIdentity) -> bool:
        """Member of the admin group?"""
        return bool(self.settings.admin_group and self.settings.admin_group in ident.groups)
