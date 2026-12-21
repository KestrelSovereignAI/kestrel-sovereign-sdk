# Native conversation contract: first slice

SDK issue [#170](https://github.com/KestrelSovereignAI/kestrel-sovereign-sdk/issues/170), parent [Core #4637](https://github.com/KestrelSovereignAI/kestrel-sovereign/issues/4637).

This module describes part of the existing [Core native agent stream](https://github.com/KestrelSovereignAI/kestrel-sovereign/blob/13b795db815b8fcd0058920e739e7552349f6a11/kestrel_sovereign/endpoints/agent.py#L1069), the [Core history read](https://github.com/KestrelSovereignAI/kestrel-sovereign/blob/13b795db815b8fcd0058920e739e7552349f6a11/kestrel_sovereign/endpoints/conversations.py#L315), and the [Frinz bridge that delegates to Core](https://github.com/KestrelSovereignAI/frinz/blob/15f364dff37a3943a955cbb563340fe5b9af5bbf/frinz/endpoints/kestrel.py#L3201). It does not describe legacy Frinz JSON-SSE or bridge SSE. Version 1 identifies this SDK schema and its fixtures; it is **not** negotiated by either host API.

- Use the canonical `ConversationHistory` projection for details. It preserves the opaque session ID, ordered messages, public role (including `operator_notice`), and encryption/read flags. New host decorations do not become part of this projection implicitly.
- Serialize `ContinueConversationRequest` for a continuation using the selected session's exact ID. Not all real IDs are UUIDs. Refuse a missing or mismatched `X-Session-Id` before rendering any content. The echo is only a binding check, not evidence of existence or ownership. The backend must enforce both at admission. The SDK does not enforce host authorization.
- Decode `text/plain` as incremental UTF-8. ASCII record separators enclose Core controls in order. A `REVISE` marks the pre-tool/post-tool boundary and does not by itself retract prose. A `RETRACT` addresses one invocation; the adapter must match it to the original request and invalidate only that live prose. The reference decoder emits observations, not state transitions. Optional THINK, TOOL and PART controls are consumed but not rendered or interpreted by this first slice.
- Limits on buffered controls are explicit client policy measured in UTF-8 bytes, not a new host limit. Invalid UTF-8, malformed recognized controls, and an unfinished control at EOF are framing errors. Never show frame payloads as text or report them in errors.
- EOF is not a success, failure, stop, or persistence acknowledgement. Core's current in-band stop/error notices are formatted text. Do not infer terminal state by matching prose or by whether some tokens appeared. Reconcile with an authorized history read instead of blindly retrying an uncertain delivery.

## Cross-language generation and fixtures

`native_conversation_schema()` generates a canonical JSON Schema Draft 2020-12 bundle from the SDK models. A TypeScript consumer should generate its types and build runtime validators from the same named definitions (`ContinueConversationRequest`, `ConversationHistory`, `StreamEvent`); do not hand-maintain a parallel interpretation. `StreamEvent` describes normalized observations **after** decoding, not JSON sent by the host. Export without changing either host:

```sh
python -c 'import json; from kestrel_sdk.native_conversation import native_conversation_schema; print(json.dumps(native_conversation_schema(), indent=2, sort_keys=True))'
```

The golden JSON fixture is packaged at `kestrel_sdk/testing/fixtures/native_conversation_v1.json`. For each stream case, UTF-8 encode `wire`, split it at arbitrary byte offsets, and compare ordered observations after joining adjacent text events. Do not fold across REVISE or RETRACT. The fixture pins the reviewed producer revisions and includes legacy stop/error cases with no terminal proof. No installed TypeScript runtime package is shipped by this slice.

Follow-on work: define explicit existing-session admission, identity binding at the host, stable typed terminal/cancel/error receipts, and effective discovery/capability projection with Core [#4640](https://github.com/KestrelSovereignAI/kestrel-sovereign/issues/4640). Verify bridge conformance with Frinz [#923](https://github.com/KestrelSovereignAI/frinz/issues/923); generate TypeScript validators and reuse the fixtures in mobile. Standalone mobile integration remains gated on scoped auth. No provider auth, Frinz campaign or channel behavior changes here.
