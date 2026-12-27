# kestrel-sovereign-sdk

Lightweight SDK providing base interfaces, protocols, and utilities for Kestrel Sovereign feature package development. Feature packages depend on this SDK instead of the full framework, keeping dependencies minimal and development fast.

## Voice provider contracts

`kestrel_sdk.voice` defines independent TTS, STT, and realtime conversation
provider contracts. Realtime providers declare capability metadata and mint a
provider-neutral browser bootstrap (WebRTC or WebSocket); voice IDs are scoped
to their provider. Tool-call batches pair every governed function result with
one continuation, while legacy single-result methods remain available for
older adapters.

## Private inference lease providers

`kestrel_sdk.llm` defines the infrastructure-neutral boundary used when an
agent requests bounded private inference capacity. The host quotes and selects
a provider before provisioning, then activates the returned route only after
the lease reaches `ready`. Provider packages register under
`kestrel_sovereign.inference_lease_providers`; they own infrastructure state,
while Kestrel core remains the single owner of active LLM routing.

```python
from decimal import Decimal

from kestrel_sdk.llm import (
    INFERENCE_LEASE_PROVIDER_ENTRY_POINT_GROUP,
    InferenceLeaseRequest,
    InferencePrivacy,
)

request = InferenceLeaseRequest(
    request_id="agent-turn-123",
    owner_id="did:kestrel:kite",
    model="qwen3:8b",
    runtime="ollama",
    privacy=InferencePrivacy.AUTHENTICATED_ENDPOINT,
    max_hourly_cost_usd=Decimal("0.75"),
    max_total_cost_usd=Decimal("0.50"),
)
assert INFERENCE_LEASE_PROVIDER_ENTRY_POINT_GROUP == (
    "kestrel_sovereign.inference_lease_providers"
)
```

`InferenceLease.to_public_dict()` is the lease's only agent-facing serializer. It
omits the owner, endpoint, API key, and secret headers. Host code may read the
`InferenceRoute` secret values in memory to configure `LLMService`; providers
must never put credentials in public metadata or failure messages.

A READY lease may carry an `InferenceModelStatement`: the provider's statement
of what the served model accepts (`text`, `image`), bound to that lease's
`lease_id` and `model`, with an enumerated `basis` saying how the provider
knows. `InferenceLease.accepts_input()` answers from the statement alone and
returns `None` when there is none; a request's `capabilities` are never
evidence about the served model. A statement admits but does not prove: only a
live run whose answer depends on the image does that.

## Visual computer use and durable artifacts

`kestrel_sdk.computer_use` separates environment provisioning from visual
session control and existing inference routing. `kestrel_sdk.artifacts`
defines saved deliverables with immutable revisions, conflict-aware publication
and ownership independent of the producing run or computer. These are typed
contracts, not enabled runtime capabilities. See the
[contract and host-enforcement guide](docs/computer-use.md).
The optional [acquisition-custody contract](docs/environment-acquisition.md)
defines host-owned durable preparation for APIs without idempotent create;
compatible host/transport integration and publication remain separate gates.

## Provider-neutral object storage

`kestrel_sdk.objectstore` is one `ObjectStore` protocol for bytes stored by key
in a bucket, with backends for Google Cloud Storage, Azure Blob Storage and
Amazon S3. It is separate from `kestrel_sdk.storage`, the CID-addressed
IPFS/Filecoin `StorageProvider` tier.

The operations are `load`, `load_if_exists`, `save`, `save_if_absent`,
`write_if_version_matches`, `delete`, `delete_prefix`, `presigned_url`,
`durable_url`, `head` and `stat`. Reads report `ObjectStat(version, size,
metadata)`. Its `version` is opaque: compare it for equality only. The two
conditional writes refuse by name with `ObjectAlreadyExistsError` and
`VersionMismatchError`, which single-writer protocols such as a deploy lock
build on:

```python
import secrets

from kestrel_sdk.objectstore import VersionMismatchError
from kestrel_sdk.objectstore.gcs import GCSObjectStore

store = GCSObjectStore(bucket)  # None or "" raises BucketNotConfiguredError
held = secrets.token_hex(16)  # new for each acquisition: see S3 below
lease = store.save_if_absent("locks/prod", f"holder=a;lease={held};renewal=0".encode())
try:
    lease = store.write_if_version_matches(
        "locks/prod", f"holder=a;lease={held};renewal=1".encode(), expected_version=lease.version
    )
except VersionMismatchError:
    ...  # another writer changed the lock: stop
```

| Backend | Class | Extra | `version` is |
| --- | --- | --- | --- |
| Google Cloud Storage | `kestrel_sdk.objectstore.gcs.GCSObjectStore` | `[gcs]` | the object generation |
| Azure Blob Storage | `kestrel_sdk.objectstore.azure_blob.AzureBlobObjectStore` | `[azure]` | the blob ETag |
| Amazon S3 | `kestrel_sdk.objectstore.s3.S3ObjectStore` | `[s3]` | the object ETag |

No backend defaults to a bucket. A backend imports its client library only
when constructed, and raises `MissingExtraError` naming its extra when the
library is absent; importing `kestrel_sdk.objectstore` loads none of them.
Keys and metadata are limited to forms all three providers store unchanged;
the `ObjectStore` docstring gives the rules. S3 derives its ETag from the
bytes, so a writer that relies on the version keeps its state in the bytes,
and storing earlier bytes again brings back their version. Each backend
declares this as `versions_unique_per_write`: `True` on GCS and Azure, `False`
on S3. Where it is `False`, a writer that must detect every intervening write
never stores the same bytes at the key twice, deletes included: the random
lease value above, chosen at each acquisition, with the renewal counter. A
counter alone starts over when the lock is released and taken again.
An injected S3 client must be configured with `signature_version="s3v4"`.
Methods block; async callers run them with `asyncio.to_thread`.

Under architect ruling rv-4412-2, the package's non-backend modules import only
the standard library and their own package, by relative import, so the
directory can move into its own distribution with no source edit. The package
docstring lists the triggers for that move.

`tests/objectstore` runs one contract suite against in-memory fakes of all
three providers. To run it against emulators as well, set
`KESTREL_TEST_GCS_EMULATOR_URL` to a fake-gcs-server URL and
`KESTREL_TEST_AZURITE_CONNECTION_STRING` to an Azurite connection string.

## Installation

```bash
uv pip install git+https://github.com/KestrelSovereignAI/kestrel-sovereign-sdk.git
```

With encryption helpers:

```bash
uv pip install "kestrel-sovereign-sdk[crypto] @ git+https://github.com/KestrelSovereignAI/kestrel-sovereign-sdk.git"
```

The `[httpx]`, `[httpx2]`, `[a2a]` and `[tracing]` profiles select the shared `[tls]` extra,
which requires `certifi>=2026.10.23` for certifi users in the environment and
permits future bundle updates. HTTPX and requests use certifi by default;
HTTPX2 uses the operating-system trust store through truststore. Installing
certifi does not update that operating-system store. See the
[CA-removal advisory](https://github.com/certifi/python-certifi/security/advisories/GHSA-6q48-6c7w-9gw2)
and [subsequent trust-store update](https://github.com/certifi/python-certifi/releases/tag/2026.10.23).

## Vendored native A2A implementation

The `[a2a]` extra supplies one reviewed, modified copy of the official A2A Python
SDK under `kestrel_sdk.native_a2a`. Hosts and feature skill producers use this
same implementation. The wire protocol remains A2A 1.0.1; this is not an official
upstream SDK release. The base SDK still requires only Pydantic and IDNA.

The vendored package includes its Apache 2.0 license, modification notice, public
base commit, exact reviewed source tree, source/test patch, and original/relocated
file digests in `VENDORED.json`. Run `uv run python -m scripts.vendor_a2a --check` from a
source checkout to verify custody offline. Reproduce updates from an explicit
Git tree with `--source`, `--revision` and `--base`; the importer refuses an existing
output directory and never consumes dirty working-tree files.

The snapshot is upstream `main` after release 1.3.0, with the exact base
commit in `VENDORED.json`, plus Kestrel's patch in `UPSTREAM.patch`:

- HTTP+JSON error handlers re-raise Starlette `HTTPException`, so
  authentication keeps its status and challenge headers, and native HTTP+JSON
  errors use `application/a2a+json`.
- Version validation checks every `A2A-Version` header and query parameter,
  not only the first.
- JSON-RPC and REST error handling and telemetry pass registered host-control
  exceptions to the host's classifier before formatting or recording them.

### Shared source body primitives

`kestrel_sdk.native_a2a.utils.source_ownership` supplies the shared one-item
handoff, callback producer contract, partial-acquisition record and original-task
source body used by host adapters. Emissions retain their own ACK/Stop and release
the host writer before waiting for the emission mutex. Factory invocation,
iterator acquisition, advancement and registered retirement run in one caller
Task/context; original body, retirement and observer errors stay separate.

These are low-level mechanisms, **not** a Task scheduler, authority boundary or
physical Task-join receipt. A host must admit its original owner and install
completion observation before opening the dispatch gate. Calling the body in
a cancellable request Task does not provide that boundary. Stop only withdraws
demand; a blocked original owner remains pending until the host actually joins
it.

The HTTP route factories now install a request root around **both** endpoint
dispatch and ASGI response execution, including prefetch. Their standalone
policy admits one AnyIO producer and joins its actual Task before successful
request exit; Stop or caller cancellation is not a retirement receipt. A known
original close failure cannot be normalized into an ordinary response.
Every original terminal failure remains fatal at root exit, even when demand
read it or a transport projected an error payload. Opaque iteration can include
the generator's own finalizers; a later successful `aclose()` cannot certify
that an earlier iteration failure was body-only. Protocol delivery and the
root's lifetime outcome are distinct facts.
FastAPI registration preserves the actual ASGI wrapper and tenant/0.3 routes
use the same source mechanism. Compatibility gRPC streams use the coroutine
writer API, keeping their root around all writes rather than across yields.

Hosts with native ownership must explicitly pass their `SourceLifetimeFactory`
as `source_lifetime_factory` to the route factories (or compatibility gRPC
handler). The factory owns admission, observation and any typed unfinished
debt. Neither a `SourceDemand` reader, copied context nor request scope grants
host authority; native refusal must not fall back to standalone admission.
Direct dispatchers require an explicit `SourceRequest` in an active
`SourceRequestRoot` spanning response execution; `source_request_response`
provides that boundary for an ASGI endpoint. The request adapter preserves the
original payload caches instead of consuming the transport again.

### Cooperative withdrawal from known idle waits

`SourceWithdrawal` and `WakeableSource` in `utils.source_ownership` let an
opt-in source leave a known, resource-free idle wait when request demand ends.
The source receives its own explicit signal and returns normally from that
wait. Wrap its actual async generator in `WakeableSource(original, withdrawal)`.
The same `SourceAcquisition.retain_iterable()` registers the signal before
advancement and retains the actual original, even when a dispatcher exposes a
mapping generator. Withdrawal that precedes registration remains visible.
The wrapper delegates direct `anext`, `asend`, `athrow` and `aclose` calls.

A signal is sticky: create a new one for each source lifetime. It is not a
request deadline, durable-task cancellation, resource closer or authority
grant. Do not race opaque acquisition or finalizer code against it. The same
original owner must finish its own cleanup and actually join; stopped demand
or an empty queue is never a retirement acknowledgement. A blocked original
finally stays pending and an actual failed finally stays a failure. Ordinary
generators need no signal and retain their existing behavior. Base SDK imports
still do not import AnyIO; signal construction requires the `[a2a]` extra.

### Maintaining the vendored copy

This copy is Kestrel's maintained fork. Fixes land here and are not held for
upstream review, and shrinking `UPSTREAM.patch` is not a goal. Update to a new
upstream base only for a security fix, an A2A protocol change Kestrel adopts, or
an interoperability defect Kestrel hits. On a conflict Kestrel's behavior wins;
drop a patch entry only when upstream now behaves the same, as shown by the
tests in `tests/native_a2a`. Send upstream only specification defects that
affect other agents talking to Kestrel.

Everything else, including Agent Card signing and canonicalization, is
upstream's. Python imports and package-resource references are relocated;
protocol names, JSON fields and protobuf descriptors are preserved.
`tests/native_a2a` holds relocated copies of the upstream test files the patch
changes. These are SDK regressions, not a claim that Kestrel has passed the
full A2A TCK.

When importing a producer update into a fresh `--root`, use `--tests-since`
with the exact previous producer revision. The importer relocates only the
changed producer tests and their actual package ancestors, including the
shared original-resource witness. It refuses an existing test output and
requires explicit disposition of deleted or renamed tests; it never imports
all upstream fixtures or consumes dirty working-tree tests.

No runtime module alias, monkey patch, private protocol or signature fallback is
installed. A separately installed `a2a` Python package does not supply Kestrel's
SDK implementation. Full host conformance and interoperability remain host gates.

The client factory follows upstream and may select an A2A 0.3 interface, through
the retained `compat` transports, when a card offers one. Callers that require
A2A 1.0 filter the card's interfaces first. The `compat` modules are outside
Kestrel's supported client API.

Python module relocation does not create a separate Protobuf registry. The
original protocol descriptors register their names process-wide; a separately
installed A2A SDK can conflict with them, particularly SDKs for older protocol
versions. Use the vendored implementation throughout a Kestrel process rather
than importing both SDKs.

Install `[a2a]` for the supported native HTTP and signing paths. Optional upstream
database, migration and gRPC modules retain upstream dependency-error messages
that mention `a2a-sdk[extra]`; those hints do not apply to this vendored package.
Install the named optional libraries directly when using those modules, with the
requirements recorded in `UPSTREAM-PYPROJECT.toml`. Installing the external SDK
to satisfy a vendored module's hint can create the descriptor conflicts above.
The retained gRPC server does not negotiate `A2A-Version` metadata
([#91](https://github.com/KestrelSovereignAI/kestrel-sovereign-sdk/issues/91)).
HTTP handlers accept `A2A-Version` in headers or query parameters, including
case-insensitive parameter names. Every supplied value must be compatible with
the handler's version, which upstream decides by the major version alone. Empty
values mean 0.3, so a supported value cannot hide a conflicting or empty value
in another carrier.

## Dependencies

- `pydantic>=2.4.0` (base contracts; optional `[a2a]`/`[test]` require `>=2.11.3`)
- `idna>=3.20,<4` for canonical IDNA 2008 host identity
- Optional: `cryptography>=42.0` (via `[crypto]` extra)
- Optional native HTTP clients: `[httpx]` or `[httpx2]`
- Optional native A2A models: `[a2a]`
- Optional object storage clients: `[gcs]`, `[azure]` or `[s3]`
- Optional certifi policy: `[tls]`, included by the HTTP clients, A2A and tracing profiles

### A2A skill contributions

Install `kestrel-sovereign-sdk[a2a]` when consuming
`Feature.get_agent_skills()`. It returns native `kestrel_sdk.native_a2a.types.AgentSkill`
messages derived from the feature's currently exposed tool schemas. Disabled
tools are excluded, and each call returns fresh messages. Ordinary feature
imports, tool decoration and execution do not import the optional A2A SDK.
Missing required skill fields fail through the official SDK validator before
any skill list is returned.

SDK 0.40 removes the handwritten draft protocol models under `kestrel_sdk.a2a`
and the feature-level `get_agent_card()` method. SDK 0.42 supplies the native
models under `kestrel_sdk.native_a2a.types`. The serving agent owns its signed Agent Card, transport URLs
and interface configuration; features contribute skills to that card. Upgrade
the host and its consumers together for this breaking change.

### Outbound HTTP

`kestrel_sdk.security.outbound` provides the shared server-side URL policy.
`await assert_safe_url(url, allowed_schemes=("https",))` resolves DNS off the
event loop and rejects every non-public address, including mixed DNS answers.
Pass the resulting `ValidatedOutboundURL` to `pinned_httpx_async_transport()`
or `pinned_httpx2_async_transport()` and use that transport with the matching
native client's `AsyncClient`. The transport dials only those approved IPs,
preserves the original Host and TLS identity, and refuses a different scheme,
host or port. Use a separate validated transport for a redirect destination;
disable automatic redirects when the caller should refuse them altogether.

Use the returned `validated.url` for the request. Domain authorities and `host` use
the same canonical ASCII IDNA 2008 name used for DNS, origin checks, HTTP Host,
and TLS identity. Unicode names such as `straße.example` retain their distinct
IDNA 2008 identity. Domain names must satisfy IDNA 2008, including ASCII input:
names such as `my_host.example`, `ab--cd.example`, leading/trailing hyphens, and
invalid A-labels are refused before DNS even when an HTTP client permits them.
IP literals, including bracketed IPv6 authorities, are supported separately;
IPv6 spelling and explicit numeric ports are normalized in the authority.
Bracketed authorities must be IPv6 literals; unsupported IPvFuture literals
are refused, and never reinterpreted as DNS names. Brackets must delimit the
entire literal host, followed only by an optional port. Malformed placement is
refused before authority normalization or DNS. Public fetches refuse IPv6
scope identifiers because local interface/zone hints do not identify a public
remote origin, including on IPv4-mapped IPv6 addresses.
Four numeric labels must be a valid IPv4 address; ambiguous leading-zero
spellings are rejected before DNS. A directly constructed IP-literal record may
approve only that literal's address.
URL user information, raw control characters, surrounding whitespace, and
unpaired surrogates that cannot be encoded as UTF-8 are rejected before DNS.
A directly constructed validated record must agree with its URL's
origin as well as its public IP set.

Validation itself needs no HTTP extra. A client dependency is imported only
when its transport factory is called.

The address policy combines Python's address classifications with the packaged
`outbound_policy.toml` for explicit IANA non-global allocations missing from
the supported standard-library tables. This includes the
[6a44 relay address](https://www.iana.org/assignments/iana-ipv4-special-registry).

The pool retains the matching native client's finite connection limits. One
connect deadline covers all approved addresses. These transports must be the
client's only transport: explicit `proxy` or `mounts` options select other
transports and bypass the pinning boundary. TLS uses each native client's trust
store and honors `SSL_CERT_FILE` / `SSL_CERT_DIR`; httpx uses certifi by default,
while httpx2 uses the operating system store.

`kestrel_sdk.webhooks.post_webhook_json()` sends one JSON object using the
SDK's `httpx` extra. It validates and pins the HTTPS destination, supports an
optional bearer credential, returns the HTTP status, and closes the response
without reading its body by default. Use `on_accept` for a bounded JSON
object from a successful response. The optional `before_dispatch` guard
may await a durable claim after DNS validation. A `WebhookOutcomeUnknown` requires reconciliation
before another send. The SDK never follows a webhook redirect or retries a POST.

## Usage

```python
from kestrel_sdk.features.base import Feature, Tool


class MyFeature(Feature):
    name = "my-feature"

    def get_tools(self):
        return [Tool(name="my-tool", description="Does something", handler=self.handle)]
```

### Tool argument types

A `@tool` method receives each argument as the JSON type its annotation
declares. Models routinely send an integer as `"30"` or a boolean as `"true"`,
so the wrapper coerces those to `30` and `True` before the call — the same
rules the `!tool arg` command-prefix parser uses. `str`, list, and dict
parameters pass through untouched. A value that cannot be coerced, such as
`"thirty"` for an `int`, never reaches the method: the call returns
`ToolResult.failed(...)` naming the parameter and the type it expects.

JSON `null` is judged the same way, because `min(None, 100)` fails exactly as
`min("30", 100)` did. A numeric or boolean parameter accepts `null` only when
its signature admits it — `Optional[int]`, `int | None`, or a literal `None`
default — which `@tool` records as the new `ToolParameter.nullable` field. A
`null` sent for a required `count: int`, or for `max_results: int = 30`, is
refused with the same named failure instead of reaching the method.

### Command arguments

`AgentTool.parse_command_args` binds the words after a tool's
`command_prefix` to its parameters. Each parameter takes one value, so a value
containing spaces must be quoted or passed by name:

```text
!strategy-search "context window bloat"
!strategy-search query="context window bloat" kind=blockers
!schedule deadline 2026-08-26T12:00:00+00:00 self_followup '{"intent": "x y"}'
```

- A value that starts with `"` or `'` runs to the matching closing quote. Inside
  double quotes, `\"` and `\\` stand for a quote and a backslash. Single quotes
  keep everything literally, which makes them the natural way to pass JSON.
- `name=value` binds by name only when `name` is exactly a declared parameter.
  Any other `a=b` word is a positional value, and so is any quoted token.
  Positional values come first, then `name=value`.
- A quote inside an unquoted word is ordinary text, so `don't` and
  `{"repo":"x"}` arrive verbatim.

When the input cannot be bound, the method raises `CommandParseError`
(`kestrel_sdk.tools`, a `ValueError`). This covers an unbalanced quote, more
values than parameters, a parameter given twice, a positional value after
`name=value`, and an `object` or `array` value that is not JSON of that shape.
Its message names the command and the actual problem. For a tool
`search(query: str, limit: int = 10)`, `!search context window bloat` fails
with `!search: too many arguments: it takes at most 2 positional values (query,
limit) but got 3 ('context', 'window', 'bloat'); quote multi-word values or use
name=value`. Callers should show that message as the command's failure.

Only words beyond the last parameter can be detected. Unquoted words that fit
the declared parameters still bind one per parameter, so on
`search(query, kind, limit)` the line `!search context window` binds
`kind="window"`. Quote the value or pass it by name.

## Operator execution contracts

`kestrel_sdk.operator` is the public contract surface for feature-owned
operator execution. It provides immutable data models and structural
protocols for:

- exact and stable SemVer-compatible service discovery with explicit host or
  agent scope;
- authenticated, tenant-bound, time-bounded `OperatorContext` authorization
  facts;
- browser-safe execution-target discovery and authorized target resolution;
- durable run, stage, attempt, control, and external-engine-job correlation;
- authorized artifact metadata whose `href` is the canonical same-origin
  authorization endpoint or a signed HTTPS URL, never a filesystem location;
- the asynchronous `RunService` implemented against the durable workflow
  state machine.

The canonical contracts most applications need are also available from the
top-level package:

```python
from kestrel_sdk import (
    ArtifactRecord,
    ExecutionTargetReference,
    OperatorContext,
    RunControl,
    RunLaunch,
    RunQuery,
    RunService,
    ServiceReference,
    ServiceRequirement,
)
```

Feature packages publish integration seams through the discoverable
`kestrel_sdk.features` surface. Both `Feature` and `HostFeature` expose
conservative no-op defaults, so existing feature subclasses do not need to
change:

```python
from kestrel_sdk.features import (
    ContributionContractError,
    ContextClauseRegistration,
    FeaturePermissionDefaults,
    ServiceContributions,
    SetupFlow,
    SetupStepRegistration,
    WaitProviderRegistration,
    WorkflowRegistration,
    normalize_setup_flow,
    validate_contribution_owner_uniqueness,
    validate_feature_contributions,
)
```

Agent features expose these through `get_service_registrations()`,
`get_wait_provider_registrations()`, `get_workflow_registrations()`,
`get_feature_permission_defaults()`, and
`get_setup_step_registrations()`, and `get_context_clause_registrations()`.
Host features use the same methods, tied to host start/stop instead of agent
enable/disable. Sovereign calls each contribution getter
exactly once per enable or host-start transition, validates every collection
and element with
`validate_feature_contributions(feature.contribution_owner, tool_names=...)`,
using the names from that feature's actual tools. The canonical
`contribution_owner` defaults deterministically to the implementation class's
module-qualified name, never to the mutable or inherited feature `name`. This
distinguishes equal class names from independent packages and `_Foo` from
`Foo`; unusual, nested, or overlong names receive a deterministic hash suffix
and remain bounded stable tokens. A feature that needs an identity independent
of code location may explicitly override the property with a stable token.
Before registering anything, the runtime must collect the exact owners for the
complete prospective set of simultaneously active agent and host features and
call `validate_contribution_owner_uniqueness(...)`; any duplicate rejects the
whole transition. It then retains those exact validated identities plus the
exact returned registrations, callables, and implementation objects for the
whole active lifecycle and uses them for disable or host-stop teardown. A
feature must therefore construct contributed objects once per instance and
return instance-stable objects. Every registration must declare the same
lifecycle `owner` as `feature.contribution_owner`; a type mismatch, duplicate
identity, duplicate active owner, or owner mismatch raises
`ContributionContractError` and the transition fails without partial
activation. The base classes do not define or intercept `owner`: existing
subclasses may continue assigning any legacy value to `self.owner`, including
display text, objects, or `None`, without affecting contribution identity.

`ServiceRegistration`, `WaitProviderRegistration`, `WorkflowRegistration`,
`SetupStepRegistration`, and `ContextClauseRegistration` all carry that
lifecycle owner. A context-clause registration retains a zero-argument string
renderer; Sovereign owns when it renders and how the integer priority affects
deterministic ordering and budget eviction. Before a host-owned configuration
transition rerenders the complete active context-clause set, Sovereign awaits
each contributing feature's optional `prepare_context_clause_refresh()` hook.
Features may override that async hook to load state that only became readable
after a privacy or other host policy change. The hook must update only the
feature's own renderer state and must not publish context clauses itself:
Sovereign invokes every synchronous renderer only after all preparation
succeeds, then atomically commits the complete batch. The base implementation
is a no-op, so existing feature classes remain compatible.

A workflow registration represents one actor identity and an immutable tuple
containing zero or more `SourceRegistration` values. Sovereign registers the
actor once, then registers each source without duplicating the actor. Source
names must be unique across all workflow registrations returned by one feature.

Setup-step `before` and `after` values are hard topological constraints across
the complete active step set. Unknown references and cycles reject the whole
transition with `ContributionContractError`; among steps currently eligible to
run, `(order, name)` is the deterministic tie-break. `SetupFlow` defines the
stable `setup` and `check` values. `normalize_setup_flow()` also accepts the
existing Sovereign `Flow` enum (including an `Enum` that does not inherit from
`str`) or its string value.

Workflow actors and setup steps may return a value directly or an awaitable.
The runtime must inspect every result and await awaitables (the SDK helper is
`await_contribution_result()`); silently dropping a coroutine is a contribution
contract violation.

Permission defaults are subordinate to authentication, capability, tenancy,
privacy, and other non-overridable policy gates. At the feature-permission
layer, `deny` rejects without prompting; `always_ask` prompts every invocation;
`ask` prompts unless a durable applicable decision exists; `session` may reuse
approval only in the current authenticated session; `allow` runs under an
explicit applicable grant; and `auto` uses Sovereign's automatic-policy path.
Sovereign must keep a parity gate covering the exact six SDK values and every
enforcement branch, rejecting unknown or incompletely mapped values.

These contracts establish permanent ownership boundaries:

| owner | responsibility |
| ----- | -------------- |
| SDK | Data models, protocols, validation, and declarative contribution shapes only. It owns no registry, persistence, authentication service, engine adapter, or lifecycle manager. |
| Sovereign (row 2) | Active registries, authentication and authorization enforcement, entitlement and target resolution, contribution registration/teardown, and feature lifecycle. |
| Workflows | Durable run state, idempotency records, stage/attempt history, controls, external-job links, and artifact records. Telemetry is not authoritative workflow state. |
| Feature packages | Execution engines, service implementations, workflow actors, setup steps, wait providers, and console panels. |

The browser receives opaque target IDs, bounded descriptors, capability names,
and authorized artifact links. Browser requests must never supply or
recover host filesystem paths, executable commands, environment variables,
credentials, or secrets. Sovereign resolves an authorized opaque target
server-side and feature-owned engines decide how that target is executed.

The canonical artifact URL is
`/authorized/artifacts/<opaque-artifact-id>`. The ID is an authorization lookup
key, not a filename: the endpoint rechecks the caller's tenant and artifact-read
authority on every request. Absolute artifact URLs are accepted only in the
validated signed-HTTPS form; the runtime must also enforce an explicit origin
allowlist and render external links with a safe browser policy that prevents
opener, credential, and referrer leakage. Service consumers must resolve an
exact `ServiceReference` or compatible `ServiceRequirement` for each immediate
operation and must not cache the returned implementation across feature
lifecycle changes.

Run launches bind tenant, source identity, boundary, target, and capability to
the trusted operator context. An agent-mediated request must use agent source
provenance; it cannot claim to be manual. The runtime assigns
`RunRecord.accepted_at` and advances `state_changed_at` plus the monotonic
`sequence` concurrency token; it does not accept a caller-created timestamp.
Every service method rechecks context freshness and its exact action. Launch
idempotency uses trusted tenant/action/key scope, while controls additionally
scope run and optional retry stage. A control may require an `expected_sequence`
compare-and-set precondition without adding that precondition to its idempotency
scope. Exact replay returns the original outcome; conflicting keys, illegal
transitions, and state races raise a typed conflict. Durable external-job and
artifact attachments require `run.attach`; `run.read` authorizes only run,
stage, and attempt reads, while artifact retrieval separately requires
`artifact.read`. Retry preserves the durable run ID and creates (or replays) a
stage attempt. Run discovery uses bounded `RunQuery`/`RunPage` cursors.
`RunPage` stores at most 100 records and rejects every duplicate `run_id`, even
when the repeated records are exactly equal. `RunRecord.authorize()` itself
turns a tenant mismatch into the same typed `RunNotFoundError` used for
tenant-scoped absence, so globally resolved IDs cannot create a cross-tenant
existence oracle. For a tenant-visible record, freshness, action, boundary,
and capability denials remain `OperatorAuthorizationError`. Stage and attempt
tuple listings are deterministically ordered and return only the first
requested bounded result set; unlike run discovery, they currently expose no
continuation cursor.

## Host features (host/fleet scope)

`Feature` **is a subagent** — each instance is bound to one agent (`self.agent`),
mounts its router under that agent's prefix, and can be called as a tool with its
own LLM context. `HostFeature` is the **host/fleet-scoped** sibling: it runs once
per host, has **no agent binding**, mounts its router at the host root, and lives
across host start/stop rather than agent enable/disable. It is what
`kestrel-sovereign` discovers and mounts, and what fleet-observability host
features implement.

```python
from kestrel_sdk import HostFeature, HostContext, UIContributions


class FleetObservability(HostFeature):
    name = "fleet-observability"  # stable slug for discovery / mounting
    capability = "fleet.observe"  # optional capability gate

    def get_router(self):
        # Mounted at the HOST ROOT — no agent prefix, no get_agent dependency.
        from fastapi import APIRouter

        router = APIRouter()
        # ... host-scoped routes ...
        return router

    async def on_host_start(self, ctx: HostContext):
        # Host-scoped store handle built on the SDK's OWN storage layer.
        # The feature layer (entities + a fleet TenantContext) is layered on
        # top of this handle — the SDK stays dependency-free.
        target = self.resolve_host_engine_target(ctx.config["host_db_url"])
        self.db = ctx.db
        await ctx.backplane.subscribe("fleet.events", self._on_event)

    async def _on_event(self, event):
        # Handle a live fleet event (persist, fan out to console, etc.).
        ...

    async def on_host_stop(self, ctx: HostContext):
        await ctx.backplane.close()

    def get_ui_contributions(self):
        return UIContributions(
            static_dir="/pkg/fleet/static",
            modules=["fleet-panel.js"],
            capability=self.capability,
        )
```

| aspect        | `Feature`             | `HostFeature`                        |
| ------------- | --------------------- | ------------------------------------ |
| scope         | one subagent          | host / fleet                         |
| binding       | `self.agent`          | none (`HostContext` at runtime)      |
| router mount  | under agent prefix    | host root (no prefix, no `get_agent`)|
| lifecycle     | enable / disable      | `on_host_start` / `on_host_stop`     |
| store         | agent store           | host backend under fleet tenancy     |
| called as tool| yes (A2A)             | no                                   |

`HostContext` is a minimal, `runtime_checkable` Protocol exposing the host `db`
backend, a pub/sub `backplane` handle, and host `config`. `UIContributions` is a
pure-data dataclass (`static_dir` / `modules` / `css` / `capability`) shared by
agent and host features, so feature packages never need to import Sovereign or
carry a fallback copy just to describe their console assets.

## Application extensions

Application packages can customize agent prompt context through the SDK-owned
`AppExtension` contract without importing the Sovereign runtime:

```python
from kestrel_sdk import AppExtension


class CompanionExtension(AppExtension):
    def get_system_prompt_prefix(self) -> str:
        return "You are this application's companion persona."
```

Sovereign consumes this contract and keeps a compatibility re-export at its
historic import path.

## Database surface (entity feature packages)

Feature packages that need raw SQL or ORM access (e.g. `kestrel-feature-entities`)
develop against `kestrel_sdk.storage.database`:

```python
from kestrel_sdk.storage.database import (
    DatabaseBackend,  # async ABC: execute / fetch_* / transaction
    PrivacyMode,  # 6-mode enum
    EngineTarget,  # frozen dataclass: url, persistent, description
    resolve_engine_target,  # PrivacyMode + fallback_url -> EngineTarget
)

target = resolve_engine_target(PrivacyMode.NORMAL, "postgresql+asyncpg://...")
# target.url is the SQLAlchemy URL the feature should bind its ORM engine to.
# Volatile modes (EPHEMERAL/ISOLATED) ignore fallback_url and return
# in-memory or tempfile sqlite URLs with persistent=False.
```

To get the **active** `DatabaseBackend` instance at runtime, features access it
through the agent context they already receive in their `Feature.__init__`:

```python
class MyEntityFeature(Feature):
    def __init__(self, agent):
        super().__init__(agent)
        self.db: DatabaseBackend = agent.db  # provided by sovereign
```

The SDK declares the `DatabaseBackend` ABC; sovereign provides the concrete
`SQLiteBackend` / `PostgresBackend` instance via `agent.db`. Feature packages
should never instantiate their own backend — that creates a parallel
connection pool and bypasses the agent's privacy enforcement.

`DatabaseBackend.owns_open_transaction` reports the current task's native
transaction scope. `True` includes joined scopes and savepoints whose writes
still depend on an outer commit; `None` means ownership is unknown. A caller
that must commit before publishing a credential or making an external request
must require exactly `False` before starting its transaction. The native Core
SQLite and PostgreSQL backends already provide this ownership check.

## Isolated-feature configuration transitions

An isolated service can opt into a host-only configuration lifecycle request
when it needs to clean up resources using its **old** effective config before a
replacement (for example, retiring a Telegram webhook with the old token).
This is capability-negotiated: older services advertise no
`config_transition` capability, and hosts must use their existing replacement
flow without sending a transition RPC.

```python
from kestrel_sdk.isolated_feature import (
    ConfigTransitionResult,
    IsolatedFeatureService,
)


class TelegramService(IsolatedFeatureService):
    def __init__(self):
        super().__init__(name="telegram", version="1.0.0")
        self.advertise_config_transition()

    async def on_config_transition(self, next_config):
        # self.host_config is still the old effective config here.
        await self.retire_webhook(token=self.host_config["token"])
        # The host must now stop and replace this process with next_config.
        return ConfigTransitionResult.restart_required()
```

The host checks `client.supports_config_transition` and calls
`await client.prepare_config_transition(next_config)`. A `restart` result means
the hook completed ordered cleanup and the host must replace the process. A
service that can atomically switch its own resources may opt in with
`advertise_config_transition(supports_live_apply=True)` and return
`ConfigTransitionResult.applied()`; only then does the SDK update
`service.host_config` to the next config and the host may retain the process.
Failures raise `ConfigTransitionError` and leave the old config active.

If a caller cancels or times out a transition after it has started, the SDK
does not attempt to cancel the child hook: the request may already be on the
wire. It re-raises the cancellation locally and fences the client for process
replacement, so the host must stop and start the child with its known next
config rather than issue more tools or transitions against an unknown outcome.
`SubprocessIsolatedFeatureClient` retains that next config before releasing the
cancelled call, so its following `stop()` / `start()` replacement initializes
the new child with the intended effective config. A normal hook failure leaves
the old config retained because the existing child remains the known-safe
instance. Its process lifecycle, transition, and health calls are serialized
to keep a probe from spanning that state change. `stop()` is the exception:
it cancels an in-flight startup, health probe, or transition before taking its
bounded shutdown/terminate path, so a wedged child cannot block replacement.
Likewise, child/transport failures are reported as the generic typed
`ConfigTransitionError`; no transport or configuration detail is reflected in
the public lifecycle message.

The JSON-RPC method is `lifecycle/config-transition`, not a `tools/*` method,
so it is never agent-callable. The client serializes public transition and
shutdown calls: a transition already under way completes or fails before a
queued shutdown starts, while a transition begun after shutdown fails locally.
The service also processes transition and shutdown requests in stream order;
health requests queued behind a transition see its final state. Config values
are not logged or reflected in lifecycle error envelopes.

## Private host ingress

An isolated service can register bounded JSON callbacks for its trusted host
without creating agent-callable tools. Registration advertises the versioned
`host_ingress` capability during `initialize`; the host can call only the
registered names with `client.call_host_ingress(...)`. Legacy or malformed
capabilities, unknown names, malformed JSON, and oversized payloads fail
closed before the host writes the request.

```python
from kestrel_sdk.isolated_feature import IsolatedFeatureService


class ChannelService(IsolatedFeatureService):
    def __init__(self):
        super().__init__(name="channel", version="1.0.0")
        self.register_host_ingress("routing-update", self.apply_routing_update)

    async def apply_routing_update(self, payload):
        # payload is a strict JSON value, bounded to 64 KiB on both sides.
        self.routes = payload["routes"]
        return {"accepted": True}


# Host side, after initialize:
await client.call_host_ingress("routing-update", {"routes": ["primary"]})
```

Ingress uses the private `host/ingress` JSON-RPC method, never `tools/*`, so
it remains absent from `tools/list` and agent tool inventories. Synchronous
handlers run in a worker thread; native async handlers preserve normal request
concurrency. Ingress is rejected once shutdown or restart-required lifecycle
fencing begins, and public errors never reflect handler exceptions or payload
values.

### Private channel callbacks

Use `kestrel_sdk.channels.webhook.CHANNEL_WEBHOOK` (`channel-webhook-v1`)
for providers whose signed JSON the host can verify on the original bytes.
The host selects an account from its own configuration, checks the signature
and sends bounded JSON to that account's isolated normalizer. A service
registers the capability with `register_host_ingress` and returns
`ChannelCallback(...).to_payload()` or `None` to reject the batch.

The host validates the result with `ChannelCallback.from_payload` and checks
the returned account before routing. Only `IncomingText` can reach cognition.
`UnsupportedMedia` contains just the direct envelope so the host can offer
a text-only notice. Treat the peer as opaque. The phone field is optional.
`DeliveryUpdate` carries a status for an earlier send. An empty event list
means there is nothing to process. Only acknowledge accepted work after
durable admission. No callback field selects a tenant or authorizes a reply.
Require the negotiated capability on both sides. For a simple outbound JSON
notification without conversation state, use `post_webhook_json`.

For private replies, bind a `PrivateReply` to the authenticated inbound
event in host code. An isolated feature can implement `channel-prepare-v1`
to encode the body and `channel-accepted-v1` to turn a successful response
into an `AcceptedReply`. Credentials, the HTTPS URL and the decision to send
belong to the host. Never advertise these operations as agent tools.

### Sponsor-funded work

`kestrel_sdk.spending` defines one nonrenewing `SpendingWindow`, a
`CostCeiling` for the entire operation and a `BudgetSnapshot` for reporting.
Use integer USD millionths. Convert decimal liabilities with `usd_micros`,
which rounds upward. Include every model, delivery and overhead cost.
The fixed hold counts against the same limit for the entire window.
Use `FixedExposure.from_hosting_costs` with decimal USD for the same period.
It rounds the combined maximum up and the guaranteed baseline down. Exclude
only costs already committed without the pilot. Model each provider attempt,
including retries, with `InferenceTariff` and the sum of enforced input
context maxima across all billable prompts, including repeated inputs. Enter the highest billable rates in USD millionths per
million tokens, including cache writes, priority and reasoning. Bound output
across every choice. Set `input_lines` and `output_lines` to the maximum
numbers of separately rounded input and output charges. Reserve all additional
fees, minimums and rounding allowances in `request_micros`. Reject any route whose
price, context or other charges cannot be constrained before dispatch.

Only the host can authorize paid work. Use Sovereign Core's transactional
`SponsorBudget` for reservations and claims across processes. A local
snapshot can be stale and grants no authority to spend.

## Idle retirement and inbound producers

An isolated service that may be retired by an idle-runtime policy must declare
whether it owns an unmanaged inbound producer. A producer polls, listens, or
otherwise receives work without a host tool call or private host-ingress call.

```python
from kestrel_sdk.isolated_feature import IsolatedFeatureService

service = IsolatedFeatureService(name="utility", version="1.0.0")
service.advertise_inbound_producer(False)  # Safe for host idle retirement.

# Host side, after initialize. This is true only for an exact False declaration.
assert client.idle_retirement_is_declared_safe
```

Use `True` for services with an independent poller or listener. Services that
omit the declaration remain ambiguous so compatible hosts keep them resident
unless an operator explicitly opts that named feature into retirement. Hosts
can inspect `client.inbound_producer_declaration`, which is `None` for missing
or malformed child metadata and therefore never authorizes retirement.

Declare producer ownership before `initialize`. If it derives from host config,
call `advertise_inbound_producer()` from the service's `configure()` hook; that
hook runs inside the initialize handshake before capabilities are assembled.
The value is frozen after the successful handshake because the host caches
negotiated capabilities. If a configuration transition would change whether
the service owns a producer, return `ConfigTransitionResult.restart_required()`
so the replacement child re-advertises its current value. Do not live-apply
that transition.

## Isolated tool execution context

Hosts can attach trusted, versioned invocation metadata to an isolated
`tools/call` without adding scheduler fields to user tool arguments. New SDK
services advertise the `tool_execution_context` capability; a host that passes
context fails closed against legacy services that do not advertise it.

```python
from kestrel_sdk.isolated_feature import (
    ToolExecutionContext,
    ToolExecutionTrigger,
    get_tool_execution_context,
)

# Host side: retain this idempotency key across retry attempts.
context = ToolExecutionContext(
    invocation_id="occurrence-execution-123",
    idempotency_key="payment-effect-123",
    attempt=2,
    trigger=ToolExecutionTrigger(
        kind="scheduler",
        id="occurrence-123",
        source_id="daily-payment-job",
    ),
)
await client.call_tool("charge", {"amount": 100}, context=context)


# Isolated handler side: this is task-local and never merged into arguments.
async def charge(arguments):
    context = get_tool_execution_context()
    if context is not None:
        await effect_boundary.deduplicate(context.idempotency_key)
```

The context schema has no free-form metadata field: it accepts only bounded
invocation, idempotency, retry, trigger identifiers, and timezone-aware trigger
timestamps. The service clears it after every successful, failed, or cancelled
invocation; `asyncio.to_thread` sync handlers receive the same active context.

## Channels, Delivery, And Output Contracts

Channel and delivery packages use SDK contracts rather than importing from the
full framework:

```python
from kestrel_sdk.channels import ChannelAdapter, ChannelMessage
from kestrel_sdk.delivery import DeliveryProvider, DeliveryTask, DeliveryResult
from kestrel_sdk.outputs import OutputEvent, OutputKind
```

Feature packages register concrete channel adapters through:

```toml
[project.entry-points."kestrel_sovereign.channel_adapters"]
telegram = "kestrel_channel_telegram:TelegramAdapter"
```

Delivery providers register through:

```toml
[project.entry-points."kestrel_sovereign.delivery_providers"]
sendgrid = "kestrel_delivery_sendgrid:SendGridDeliveryProvider"
```

The SDK owns only the public contracts. The framework owns runtime privacy
checks, signal dispatch, durable queues, and server composition.

## Timeline Protocols

Timeline implementations (e.g., story archive, health timelines) use SDK protocols for cross-package interoperability. The SDK provides three core protocols: `TimelineProtocol` defines the minimal shape any timeline must conform to, `TimelineSharingProtocol` enables pluggable serialization formats (JSON, FHIR, IPFS), and `VectorSearchBackend` abstracts semantic search across different vector stores (pgvector, pure-Python cosine).

### Implementing TimelineProtocol

Any class with the required attributes can serve as a timeline:

```python
from datetime import datetime


class StoryTimeline:
    def __init__(self):
        self.id = "timeline-123"
        self.agent_did = "did:key:abc"
        self.subject_name = "Jane Doe"
        self.title = "Jane's Life Story"
        self.coherence_score = 0.95
        self.created_at = datetime.now()
```

### Sharing and Serialization

Use `JSONTimelineSerializer` for default JSON output, or implement `TimelineSharingProtocol` for custom formats:

```python
from kestrel_sdk.timeline import JSONTimelineSerializer, TimelineSharingProtocol
import json

# Default JSON sharing
serializer = JSONTimelineSerializer()
data = serializer.serialize(timeline, events, people)


# Custom FHIR serializer
class FHIRTimelineSerializer:
    content_type = "application/fhir+json"

    def serialize(self, timeline, events, people) -> bytes:
        # Convert to FHIR Bundle format
        bundle = {"resourceType": "Bundle", "entry": [...]}
        return json.dumps(bundle).encode("utf-8")
```

### Vector Search

Implement `VectorSearchBackend` for semantic timeline search. The SDK ships two reference implementations in [`kestrel-feature-story-archive`](https://github.com/KestrelSovereignAI/kestrel-feature-story-archive): `PgVectorBackend` (PostgreSQL with pgvector extension) and `PurePythonBackend` (SQLite with cosine similarity).

```python
from kestrel_sdk.timeline import VectorSearchBackend


class MyVectorBackend:
    async def knn(self, query_embedding: bytes, k: int, filter: dict | None = None):
        # Return k-nearest neighbors by cosine similarity
        return [("event-5", 0.95), ("event-12", 0.89)]

    @property
    def supports_filters(self) -> bool:
        return True  # Can filter by timeline_id at query time
```

For a full timeline implementation with persistence, embeddings, and IPFS export, see [`kestrel-feature-story-archive`](https://github.com/KestrelSovereignAI/kestrel-feature-story-archive).

## Configuration

No environment variables required. This is a development-time dependency only.

### Governed dynamic-tool bindings

`ToolSchema.model_visible` is model-exposure metadata. A host can keep an
app-only tool in its governed registry while omitting it from model schemas.
The flag does not grant permission or change the tool's argument schema.

Hosts implementing `GovernedToolBinding` report the actual normalized tool
name and retain the original registration identity. `invoke(arguments,
session_id=..., operation_id=..., source=...)` must re-enter normal permission, approval,
argument-validation and dispatch-evidence handling and recheck the target
before execution. `is_current` is diagnostic information; it is never
permission to call a tool directly. Removed or replaced registrations fail
with `ResourceConflict`. Unconfirmed effects/evidence fail with
`ResourceOutcomeUnknown` and must not be automatically repeated.
The bounded `operation_id` marks one intended operation and is reused only
when resubmitting that operation. It grants no authority and does not prove
an outcome; hosts validate their documented bounds before admission.

`ResourceOutcomeUnknown` delivery evidence also survives explicit exception causes
and `ExceptionGroup` members. `kestrel_sdk.resources.observed_outcome_unknown`
returns those original errors once each, excludes incidental handling context,
and never grants host execution authority. Tool wrappers preserve a carrier
containing that evidence instead of converting it into an ordinary failure.

A host declaring `supports_durable_tool_effects = True` owns tool error
classification. Feature wrappers capture that contract before execution and
propagate the original exception so the host can settle its admitted effect
before projecting a public error. Changing the declaration during execution
cannot erase the error. The declaration grants no execution authority.

Native JSON-RPC/HTTP+JSON error boundaries also honor the existing process-wide
`kestrel_sdk.features.host_errors.register_control_error_predicate` policy, before
projecting unary or streaming failures. Classified control keeps its original
exception/compound evidence for the embedding's owned caller, not an ordinary
`InternalError` response. No private host exception object is serialized onto
the wire, and bare cancellation is not globally reclassified. The host still
owns its transport, deadlines, original invocation and cleanup; this policy
alone is not an incremental in-process streaming transport. The embedding must
also preserve classified control in its surrounding ASGI exception handlers;
the SDK does not replace an application's middleware or HTTP error policy.

These bindings are in-process host interfaces, not wire credentials. The
host implementation is required; the SDK itself does not execute tools.

SDK 0.55 adds native actions to that same binding contract. A tool's static
`native_actions` mapping contains `NativeAction` declarations: a name, native
method, sealed JSON Schema bytes and the original handler. Hosts capture the
mapping atomically with the tool, so later additions cannot extend a retained
binding. Ordinary tools declare an empty read-only mapping.

`invoke_action(name, arguments, native_action=context, session_id=...,
operation_id=...)` uses the original tool's permission target and the existing
dispatch, hooks and durable evidence path. The registered handler supplies
execution; callers supply no callback. Action approvals are single use and
cannot persist permission for ordinary calls.

`NativeActionContext` is immutable identity metadata: the original registration,
original Task contract digest, local target handle, remote-target digest, attribution, optional
View/conversation labels and input revision. It contains no parameters or raw
remote Task ID. A label does not grant authority or re-adopt a View. Hosts
independently verify live original ownership and pin the context across hooks.
Native params use the existing `HookInput.tool_input` and `updated_input`, so
security hooks see what would execute. Decided params require fresh validation
against the captured schema and target before the native send. This contract
alone does not activate MCP Tasks.

`DeferredToolResult` (from `kestrel_sdk.tools`) lets an installed feature defer
private render delivery until the host finishes post-tool hooks. It wraps an
ordinary tool-result dictionary and a synchronous `publish` factory returning
typed parts. A tool wrapper calls `for_tool(name, pending_parts)` to transfer
the factory once while adding its metadata and ordered buffered parts. The
host calls `finalize(post_hook_result, allowed=decision)` once after policy,
passing the actual post-hook object and a real boolean decision. Any post-tool
DENY, ASK or stop must set `allowed=False`, even when the public envelope is
unchanged. Its `FinalizedToolResult` carries the plain `result`, only
the new `parts`, and a `withheld` flag. The host then applies its normal part
sanitization and delivery.
Existing envelope parts keep their ordering. If a hook changed the public
envelope or replaced the object, the private factory is consumed without being
called. The optional `DeferredToolResultHost` protocol lives on the **agent
passed to `Feature.__init__`**: a feature checks
`getattr(self.agent, "supports_deferred_tool_results", False) is True` before
advertising dependent UI. `for_tool(..., include_success=True)` additionally
provides Core's status-derived `success` field; the default preserves the SDK
wrapper's envelope. JSON and copies
carry only public data; pickling the private capability is refused. Hosts must
explicitly implement this boundary before features advertise dependent UI.
Finalization does not itself confirm a durable audit or authorize an HTTP reader.
Generic reconstruction helpers that recreate the subclass (including
`dataclasses.asdict`) are unsupported; convert to `dict` for a public projection.
`isinstance(agent, DeferredToolResultHost)` is structural introspection; it
does not check the flag's value and must not be used as the capability gate.
Transfer and finalization errors raised after arguments are accepted propagate
after consuming the factory. Missing required arguments fail before entry and
do not consume it. These failures
must be reported as delivery failures; they never justify replaying a tool that
may already have acted. Hosts must not silently treat failed private delivery as
success or retry the factory. The post-hook public projection is still available
separately from the private capability for an explicit failure report.

For a concrete chat destination, a host passes an optional
`ToolPublicationContext(agent_id=..., session_id=...)` to `finalize(...,
context=...)`. A publisher reads its original result's `publication_context`
property **inside the factory**. Wrapper transfers preserve that association;
concurrent results have independent destinations. The property is `None`
outside the callback, including after errors, and for headless delivery. The
context never enters the public dictionary or its JSON. Existing zero-argument
factories and context-free finalization retain their contract.

Features that require a chat destination must check both host flags exactly:
`supports_deferred_tool_results is True` and
`supports_tool_publication_context is True`. The optional `ToolPublicationHost`
protocol describes that host surface; structural `isinstance` alone does not
check the values. This second flag promises host-selected chat context **after
completed post-tool policy and required dispatch persistence**. The SDK does
not perform that persistence. IDs in `ToolPublicationContext` are association
metadata, not authorization: a view controller still authenticates the reader
and checks agent/session access and connection lifetime on every operation.

## Development

```bash
uv pip install kestrel-sovereign-sdk && uv pip install -e .
uv run pytest
```

SDK 0.57 adds opaque reply buttons for direct text turns. Populate
`PrivateReply.buttons` with distinct `ReplyButton(choice_id=..., label=...)`
values and keep the meaning in the trusted host. A response is an
`IncomingSelection` with its own message ID, the original provider message
ID in `in_reply_to`, and the opaque choice. Match all three to a still-live
request and its account, peer and owner before deciding once. Never route
selections to chat or infer consent from a label or text. Services without
the private ingress contracts continue to use their original channel API.
