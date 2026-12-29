"""The table of operations."""

from __future__ import annotations

import re
from typing import Annotated, Final, Literal, NamedTuple

import msgspec
from msgspec import Meta

from ..contracts import (
    BandPlan,
    DecoderInstance,
    FrequencyBookmark,
    Part,
    ReceiverConfiguration,
    ReceiverLease,
    ReceiverSession,
    Recording,
    ScanJob,
    ScanProfile,
    SDRNode,
)
from . import accounts as a
from . import catalogue as c
from . import decoders as d
from . import notices as n
from . import radios as r
from . import recordings as rc
from . import scans as s

#: How each refusal is told in HTTP. The code in the body is what counts.
_STATUS: Final[dict[str, int]] = {
    "bad_frame": 400,
    "bad_record": 400,
    "newer_schema": 400,
    "not_signed_in": 401,
    "sign_in_failed": 401,
    "not_allowed": 403,
    "password_needed": 403,  # nosec B105 - a status
    "foreign_request": 403,
    "not_found": 404,
    "not_offered": 409,
    "name_taken": 409,
    "last_administrator": 409,
    "too_many": 409,
    "too_large": 413,
    "out_of_range": 422,
    "weak_password": 422,  # nosec B105 - a status
    "too_many_attempts": 429,
    "too_many_requests": 429,
    "in_use": 409,
    "no_lease": 409,
    "not_enabled": 409,
    "not_running": 409,
    "changed_meanwhile": 409,
    "not_renewed": 409,
    "still_used": 409,
    "built_in": 409,
    "node_not_admitted": 403,
    "join_refused": 403,
    "internal_error": 500,
    "unavailable": 503,
    "node_offline": 503,
    "radio_lost": 503,
    "radio_busy": 503,
    "no_permission": 503,
    "radio_failed": 503,
    "held_by_system": 503,
    "driver_missing": 503,
    "driver_failed": 503,
    "wrong_setting": 503,
    "nothing_to_scan": 409,
    "notice_needed": 403,
    "not_for_everyone": 403,
    "interrupted": 503,
    "storage_full": 507,
    "storage_failed": 503,
    "no_answer": 504,
}


def status_of(code: str) -> int:
    """The HTTP status of a refusal. A test compares the table with the codes."""
    return _STATUS[code]


class Health(Part, frozen=True, kw_only=True):
    """Whether the platform works, and nothing about it."""

    status: Annotated[Literal["ok"], Meta(description="ok")] = "ok"


class Metrics(Part, frozen=True, kw_only=True):
    """Numbers for Prometheus. The API gives the text itself and not this record."""

    text: str


#: The longest body of most operations, in bytes.
USUAL_BODY: Final = 64 * 1024
_PLACE: Final = re.compile(r"\{([a-z_]+)\}")


class Operation(NamedTuple):
    """One thing that a client can ask for."""

    #: Also the name of the action in the audit log.
    name: str
    method: str
    #: Below ``/api/v1``.
    path: str
    summary: str
    #: The least role. ``None`` is everyone, signed in or not.
    role: a.Role | None
    takes: type[msgspec.Struct] | None = None
    query: type[msgspec.Struct] | None = None
    gives: type[msgspec.Struct] | None = None
    #: The password must have been given within the last five minutes. No token can.
    proof: bool = False
    #: Whether a token will do. Not for what belongs to a person's sign-in.
    token: bool = True
    #: Refusals of its own, besides those that follow from the fields above.
    refuses: tuple[str, ...] = ()
    #: Whether a change gets a line in the audit log. Tuning does not: the log says
    #: who had which radio and when, and not what they listened to.
    logged: bool = True
    #: Asked by a program that has no key yet, so nobody looks for a page of the console.
    by_machine: bool = False
    #: What a file is that is given instead of a record. A part of it can be asked for.
    file: str | None = None
    #: What an answer is that a program reads as it stands. It is the ``text`` of ``gives``.
    plain: str | None = None
    #: How long a body may be, in bytes. Where that is more than usual, the body is read
    #: only for somebody who may do this.
    largest: int = USUAL_BODY

    @property
    def writes(self) -> bool:
        """Whether it changes something, and so must come from the console itself."""
        return self.method != "GET"

    @property
    def takes_much(self) -> bool:
        """Whether its body can take long to read and to check."""
        return self.largest > USUAL_BODY

    @property
    def places(self) -> tuple[str, ...]:
        """The names of the ids in the path."""
        return tuple(_PLACE.findall(self.path))


_VIEW: Final = a.Role.VIEWER
_USE: Final = a.Role.OPERATOR
_ADMIN: Final = a.Role.ADMINISTRATOR
_A_PLAN: Final = 1024 * 1024
#: More than all that one platform can hold with names and notes of an ordinary length.
_A_FILE: Final = 8 * 1024 * 1024
#: What a radio can be asked in vain.
_SETTINGS: Final = ("not_offered", "out_of_range")
_RADIO: Final = (
    *("node_offline", "no_answer", "not_enabled"),
    *("radio_lost", "radio_busy", "no_permission", "radio_failed", "interrupted"),
    *("held_by_system", "driver_missing", "wrong_setting"),
)
_ALL: Final = (
    Operation("health.read", "GET", "/health", "Whether the platform works", None, gives=Health),
    Operation(
        "metrics.read",
        "GET",
        "/metrics",
        "How the platform does, as numbers for Prometheus",
        _VIEW,
        gives=Metrics,
        plain="text/plain; version=0.0.4; charset=utf-8",
    ),
    Operation(
        "account.sign_in",
        "POST",
        "/login",
        "Sign in with name and password",
        None,
        takes=a.SignIn,
        gives=a.Me,
        token=False,
        refuses=("sign_in_failed", "too_many_attempts"),
    ),
    Operation(
        "account.sign_out", "POST", "/logout", "End this sign-in", a.Role.VIEWER, token=False
    ),
    Operation("account.read", "GET", "/me", "Who I am", a.Role.VIEWER, gives=a.Me),
    Operation(
        "account.prove",
        "POST",
        "/me/proof",
        "Give the password again, for the next five minutes",
        a.Role.VIEWER,
        takes=a.PasswordProof,
        gives=a.Me,
        token=False,
        refuses=("sign_in_failed", "too_many_attempts"),
    ),
    Operation(
        "account.password",
        "POST",
        "/me/password",
        "Change my password. All my other sign-ins end",
        a.Role.VIEWER,
        takes=a.PasswordChange,
        token=False,
        refuses=("sign_in_failed", "too_many_attempts", "weak_password"),
    ),
    Operation("users.list", "GET", "/users", "All accounts", _ADMIN, gives=a.UserList),
    Operation(
        "users.create",
        "POST",
        "/users",
        "Add an account",
        _ADMIN,
        takes=a.AccountRequest,
        gives=a.User,
        proof=True,
        refuses=("name_taken", "too_many", "weak_password"),
    ),
    Operation(
        "users.change",
        "PATCH",
        "/users/{user_id}",
        "Change role or password of an account, or shut it out. Its sign-ins end",
        _ADMIN,
        takes=a.AccountChange,
        gives=a.User,
        proof=True,
        refuses=("last_administrator", "weak_password"),
    ),
    Operation(
        "users.remove",
        "DELETE",
        "/users/{user_id}",
        "Remove an account with its tokens",
        _ADMIN,
        proof=True,
        refuses=("last_administrator",),
    ),
    Operation("tokens.list", "GET", "/tokens", "All tokens", _ADMIN, gives=a.TokenList),
    Operation(
        "tokens.create",
        "POST",
        "/tokens",
        "Add a token for a program. The secret is in this answer only",
        _ADMIN,
        takes=a.TokenRequest,
        gives=a.NewToken,
        proof=True,
        refuses=("name_taken", "too_many"),
    ),
    Operation(
        "tokens.remove", "DELETE", "/tokens/{token_id}", "Remove a token", _ADMIN, proof=True
    ),
    Operation(
        "audit.list",
        "GET",
        "/audit",
        "The audit log, newest first",
        _ADMIN,
        query=a.AuditQuery,
        gives=a.AuditPage,
    ),
    Operation(
        "settings.read", "GET", "/settings", "All settings", _ADMIN, gives=a.PlatformSettings
    ),
    Operation(
        "settings.change",
        "PATCH",
        "/settings",
        "Change settings",
        _ADMIN,
        takes=a.SettingsChange,
        gives=a.PlatformSettings,
        refuses=("not_found", "password_needed"),
    ),
    Operation("nodes.list", "GET", "/nodes", "All machines with radios", _VIEW, gives=r.NodeList),
    Operation(
        "drivers.list",
        "GET",
        "/drivers",
        "The drivers of the connected machines, and whether they work there",
        _VIEW,
        gives=r.DriverList,
    ),
    Operation(
        "nodes.change",
        "PATCH",
        "/nodes/{node_id}",
        "Rename a machine, let it in or shut it out",
        _ADMIN,
        takes=r.NodeChange,
        gives=SDRNode,
        proof=True,
        refuses=("not_offered",),
    ),
    Operation(
        "nodes.remove",
        "DELETE",
        "/nodes/{node_id}",
        "Forget a machine with its radios",
        _ADMIN,
        proof=True,
        refuses=("not_offered",),
    ),
    Operation(
        "enrolments.create",
        "POST",
        "/enrolments",
        "Make the text by which a new machine joins, once and within 15 minutes",
        _ADMIN,
        takes=r.EnrolmentRequest,
        gives=r.Enrolment,
        proof=True,
        refuses=("not_offered", "too_many"),
    ),
    Operation(
        "nodes.join",
        "POST",
        "/node/join",
        "For a new machine: give the code and get a key",
        None,
        takes=r.JoinRequest,
        gives=r.Joined,
        token=False,
        refuses=("join_refused", "too_many"),
        by_machine=True,
    ),
    Operation("devices.list", "GET", "/devices", "All radios", _VIEW, gives=r.RadioList),
    Operation("devices.read", "GET", "/devices/{device_id}", "One radio", _VIEW, gives=r.Radio),
    Operation(
        "devices.change",
        "PATCH",
        "/devices/{device_id}",
        "Name a radio, choose its driver, put it into service or take it out",
        _ADMIN,
        takes=r.DeviceChange,
        gives=r.Radio,
        refuses=("not_offered",),
    ),
    Operation(
        "devices.remove",
        "DELETE",
        "/devices/{device_id}",
        "Forget a radio that is not connected",
        _ADMIN,
        refuses=("not_offered",),
    ),
    Operation(
        "lease.take",
        "POST",
        "/devices/{device_id}/lease",
        "Reserve a radio for 30 seconds, or renew that",
        _USE,
        takes=r.LeaseRequest,
        gives=ReceiverLease,
        refuses=("in_use", "no_lease", "node_offline", "not_enabled", "radio_lost"),
    ),
    Operation(
        "lease.give",
        "DELETE",
        "/devices/{device_id}/lease",
        "Give a radio back. It is closed",
        _USE,
        refuses=("no_lease",),
    ),
    Operation(
        "session.open",
        "POST",
        "/devices/{device_id}/session",
        "Open a radio with these settings",
        _USE,
        takes=r.SessionRequest,
        gives=ReceiverSession,
        refuses=("no_lease", *_SETTINGS, *_RADIO),
    ),
    Operation(
        "session.close",
        "DELETE",
        "/devices/{device_id}/session",
        "Close a radio and keep the reservation",
        _USE,
        refuses=("no_lease", "not_running", *_RADIO),
    ),
    Operation(
        "session.configure",
        "PATCH",
        "/devices/{device_id}/configuration",
        "Change the settings of an open radio",
        _USE,
        takes=r.ConfigurationChange,
        gives=ReceiverConfiguration,
        refuses=("no_lease", "not_running", "changed_meanwhile", *_SETTINGS, *_RADIO),
        logged=False,
    ),
    Operation(
        "sessions.list",
        "GET",
        "/sessions",
        "Which radio was open and when, newest first",
        _VIEW,
        query=r.SessionQuery,
        gives=r.SessionPage,
    ),
    Operation(
        "bookmarks.list",
        "GET",
        "/bookmarks",
        "All saved frequencies, the lowest first",
        _VIEW,
        gives=c.BookmarkList,
    ),
    Operation(
        "bookmarks.create",
        "POST",
        "/bookmarks",
        "Save a frequency with the settings to hear it",
        _USE,
        takes=c.BookmarkDraft,
        gives=FrequencyBookmark,
        refuses=("too_many",),
    ),
    Operation(
        "bookmarks.change",
        "PUT",
        "/bookmarks/{bookmark_id}",
        "Write a bookmark anew",
        _USE,
        takes=c.BookmarkDraft,
        query=c.Unchanged,
        gives=FrequencyBookmark,
        refuses=("changed_meanwhile",),
    ),
    Operation(
        "bookmarks.remove",
        "DELETE",
        "/bookmarks/{bookmark_id}",
        "Forget a bookmark that no scan profile needs",
        _USE,
        query=c.Unchanged,
        refuses=("still_used", "changed_meanwhile"),
    ),
    Operation(
        "scan_profiles.list",
        "GET",
        "/scan-profiles",
        "All scan profiles, by name",
        _VIEW,
        gives=c.ProfileList,
    ),
    Operation(
        "scan_profiles.create",
        "POST",
        "/scan-profiles",
        "Save what to scan and how",
        _USE,
        takes=c.ProfileDraft,
        gives=ScanProfile,
        refuses=("not_found", "too_many"),
    ),
    Operation(
        "scan_profiles.change",
        "PUT",
        "/scan-profiles/{profile_id}",
        "Write a scan profile anew",
        _USE,
        takes=c.ProfileDraft,
        query=c.Unchanged,
        gives=ScanProfile,
        refuses=("changed_meanwhile",),
    ),
    Operation(
        "scan_profiles.remove",
        "DELETE",
        "/scan-profiles/{profile_id}",
        "Forget a scan profile",
        _USE,
        query=c.Unchanged,
        refuses=("changed_meanwhile",),
    ),
    Operation(
        "band_plans.list",
        "GET",
        "/band-plans",
        "All band plans without their bands, and which one is in use",
        _VIEW,
        gives=c.PlanList,
    ),
    Operation(
        "band_plans.read",
        "GET",
        "/band-plans/{plan_id}",
        "One band plan with its bands",
        _VIEW,
        gives=BandPlan,
    ),
    Operation(
        "band_plans.create",
        "POST",
        "/band-plans",
        "Add a band plan",
        _ADMIN,
        takes=c.PlanDraft,
        gives=BandPlan,
        refuses=("too_many",),
        largest=_A_PLAN,
    ),
    Operation(
        "band_plans.change",
        "PUT",
        "/band-plans/{plan_id}",
        "Write a band plan anew",
        _ADMIN,
        takes=c.PlanDraft,
        query=c.Unchanged,
        gives=BandPlan,
        refuses=("changed_meanwhile", "built_in", "password_needed"),
        largest=_A_PLAN,
    ),
    Operation(
        "band_plans.remove",
        "DELETE",
        "/band-plans/{plan_id}",
        "Forget a band plan that is not in use",
        _ADMIN,
        query=c.Unchanged,
        refuses=("still_used", "built_in", "changed_meanwhile"),
    ),
    Operation(
        "catalogue.import",
        "POST",
        "/catalogue/import",
        "Take bookmarks, band plans and scan profiles from a file, all of it or nothing",
        _USE,
        takes=c.ImportRequest,
        gives=c.Imported,
        refuses=("newer_schema", "not_found", "password_needed", "too_many"),
        largest=_A_FILE,
    ),
    Operation(
        "notices.list",
        "GET",
        "/notices",
        "What has to be accepted before some things can be used, and by whom it was",
        _ADMIN,
        gives=n.NoticeList,
    ),
    Operation(
        "notices.accept",
        "PUT",
        "/notices/{notice}",
        "Accept a notice for the whole platform",
        _ADMIN,
        takes=n.NoticeConsent,
        gives=n.Notice,
        proof=True,
        refuses=("changed_meanwhile",),
    ),
    Operation(
        "notices.withdraw",
        "DELETE",
        "/notices/{notice}",
        "Take back that a notice was accepted. What needs it ends at once",
        _ADMIN,
    ),
    Operation(
        "scan_jobs.list",
        "GET",
        "/scan-jobs",
        "All scans, the newest first",
        _VIEW,
        query=s.ScanQuery,
        gives=s.ScanPage,
    ),
    Operation(
        "scan_jobs.start",
        "POST",
        "/scan-jobs",
        "Begin to scan as a scan profile says",
        _USE,
        takes=s.ScanRequest,
        gives=ScanJob,
        refuses=("not_found", "in_use", "not_enabled", "notice_needed", *_SETTINGS),
    ),
    Operation(
        "scan_jobs.read",
        "GET",
        "/scan-jobs/{job_id}",
        "One scan",
        _VIEW,
        gives=ScanJob,
    ),
    Operation(
        "scan_jobs.control",
        "POST",
        "/scan-jobs/{job_id}/action",
        "Pause a scan, let it go on, pass over something, or stop it",
        _USE,
        takes=s.ScanOrder,
        gives=ScanJob,
        refuses=("not_running", "too_many"),
    ),
    Operation(
        "events.list",
        "GET",
        "/events",
        "Which signals were heard, the newest first",
        _VIEW,
        query=s.EventQuery,
        gives=s.EventPage,
    ),
    Operation(
        "recordings.list",
        "GET",
        "/recordings",
        "All recordings, the newest first, and how much room they take",
        _VIEW,
        query=rc.RecordingQuery,
        gives=rc.RecordingPage,
    ),
    Operation(
        "recordings.start",
        "POST",
        "/recordings",
        "Record a channel of an open radio, where that is allowed",
        _USE,
        takes=rc.RecordingRequest,
        gives=Recording,
        refuses=(
            *("not_found", "not_running", "too_many", "storage_full"),
            *("notice_needed", "not_for_everyone", "out_of_range"),
        ),
    ),
    Operation(
        "recordings.stop",
        "POST",
        "/recordings/{recording_id}/stop",
        "End a recording, and keep it",
        _USE,
        gives=Recording,
        refuses=("not_running",),
    ),
    Operation(
        "recordings.file",
        "GET",
        "/recordings/{recording_id}/file",
        "The file of a recording that has ended: WAV, or a SigMF archive",
        _USE,
        file="audio/wav, application/x-tar",
    ),
    Operation(
        "recordings.remove",
        "DELETE",
        "/recordings/{recording_id}",
        "Delete a recording. An operator can delete their own",
        _USE,
        refuses=("storage_failed",),
    ),
    Operation(
        "decoder_kinds.list",
        "GET",
        "/decoder-kinds",
        "The decoders that this platform has, and what each of them may tell",
        _VIEW,
        gives=d.KindList,
    ),
    Operation(
        "decoders.list",
        "GET",
        "/decoders",
        "The decoders that were set up, and how they are",
        _VIEW,
        gives=d.DecoderList,
    ),
    Operation(
        "decoders.create",
        "POST",
        "/decoders",
        "Let a decoder work with a radio, whenever no person has it",
        _ADMIN,
        takes=d.DecoderRequest,
        gives=DecoderInstance,
        refuses=("not_found", "name_taken", "notice_needed", "too_many", *_SETTINGS),
    ),
    Operation(
        "decoders.change",
        "PATCH",
        "/decoders/{decoder_id}",
        "Change a decoder, stop it, or start it again",
        _ADMIN,
        takes=d.DecoderChange,
        gives=DecoderInstance,
        refuses=("name_taken", "notice_needed", "too_many", *_SETTINGS),
    ),
    Operation(
        "decoders.remove",
        "DELETE",
        "/decoders/{decoder_id}",
        "Forget a decoder. What it has understood stays until it is too old",
        _ADMIN,
    ),
    Operation(
        "decoder_results.list",
        "GET",
        "/decoder-results",
        "What the decoders have understood, the newest first, or after a given one",
        _VIEW,
        query=d.ResultQuery,
        gives=d.ResultPage,
    ),
)

OPERATIONS: Final[dict[str, Operation]] = {operation.name: operation for operation in _ALL}

#: What needs the passwords and the accounts of the platform itself, or comes from a machine
#: and not from a person.
_NOT_IN_THE_HOUSE: Final = frozenset(
    {
        *("account.sign_in", "account.sign_out", "account.prove", "account.password"),
        *("users.list", "users.create", "users.change", "users.remove"),
        *("tokens.list", "tokens.create", "tokens.remove", "nodes.join"),
        # A program needs a token for it, and there are none.
        "metrics.read",
    }
)
#: The operations where the platform lies inside the app of Home Assistant. People have signed
#: in there already, and nobody has a password here.
HOUSE_OPERATIONS: Final[dict[str, Operation]] = {
    **{name: one for name, one in OPERATIONS.items() if name not in _NOT_IN_THE_HOUSE},
    "account.confirm": Operation(
        "account.confirm",
        "POST",
        "/me/confirmation",
        "Say that I mean it, for the powerful actions of the next five minutes",
        a.Role.VIEWER,
        gives=a.Me,
        token=False,
    ),
}
#: Not a request with an answer, but a connection: see :mod:`.stream`.
STREAM: Final = Operation(
    "stream.open", "GET", "/stream", "Spectra, sound, and how the radios are, as it happens", _VIEW
)
#: What a page asks for on that connection, for the audit log.
LISTEN: Final = Operation("stream.listen", "GET", "/stream", "The sound of a channel", _USE)
