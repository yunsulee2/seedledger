# Design Decision Record — SeedLedger AX v3

## Decision

Build a **trusted-policy-bound, commit-before-reveal prospective decision system**, not a creator sales predictor.

## Why this is AX

- **Ontology:** product claim, stable creator, signal evidence, proposal, assignment, outcome are explicit entities.
- **Judgment:** evidence/compliance gates make a reversible stop/hold/seed decision under budget constraints.
- **Action:** an append-only commitment precedes server-entropy randomized waitlist reveal and invariant integer allocation.
- **Proof:** a preregistered metric/window/assignment is bound to one final result file.
- **Learning:** append-only outcomes change the capped learning-saturation component of the next campaign priority.

## Hard invariants

1. Claim text, digest, approval identity/time, official hostname, snapshot SHA, and the exact canonical primary metric come from a bundled or access-controlled trusted registry—not the portfolio caller. Metric aliases, whitespace, and case variants fail closed.
2. Creator evidence binds stable ID, field/value, allowed real path, actual file SHA-256, and timestamp.
3. No priority before evidence and compliance gates.
4. Production preview reveals no assignment, budget, seed, or experiment plan.
5. The randomization namespace is product + primary metric + stable cohort + measurement window. Campaign ID, objective, source label, and other presentation-only labels are excluded from decision identity and seed.
6. Before any commit or entropy exists, a preflight uses treatment count, minimum cell budget, the `k` lowest effective caps, and max creator share to prove **every possible treatment subset** feasible. A preflight stop writes no event, so a corrected request can receive the first commit.
7. One active product/metric lifecycle has exactly one append-only `RANDOMIZATION_COMMIT` and entropy. Same namespace plus same decision input replays the persisted decision; a material input/cohort/window change fails closed instead of drawing again. An unexpected post-commit infeasibility stays locked and never creates replacement entropy.
8. A new experiment is allowed only after the prior final outcome closes the lifecycle and the new measurement window starts after the prior outcome/window.
9. Allocation is simultaneous, largest-remainder, stable-ID keyed, and order/temporary-ID invariant.
10. Outcome is accepted only when both clocks pass: caller-planned `window_end`, and trusted `server_committed_at + attribution_window_days`. Actual server receipt time and `measured_at` must satisfy the server boundary.
11. Outcome must carry exact assigned IDs and an exact file digest/content match; one experiment has one final outcome.
12. Underpowered always means no causal claim, regardless of p-value.
13. No append onto an invalid hash chain.
14. The server receipt clock prevents caller time backdating only. It does not authenticate the result publisher or business truth; outcome SHA-256 proves submitted-file integrity only.

## Rejected alternatives

- **Generic evidence grade:** public articles do not validate a creator metric.
- **Opaque predicted ROAS:** no company training set or external validation exists.
- **Compliance after ranking:** a high score must not normalize a risky expression.
- **Sequential budget filling:** candidate order can change winners.
- **User random seed:** enables seed shopping.
- **Caller-defined metric spelling/alias:** splits one business metric into multiple lifecycle locks.
- **Caller `as_of` as the only outcome clock:** lets a backdated plan close immediately with a self-written result.
- **Commit before feasibility proof:** can burn a lifecycle lock for an allocation that never could execute.
- **Caller-declared domain/approver/URL:** lets an attacker self-approve a fabricated product policy.
- **Assignment-bearing preview:** lets a caller vary campaign labels until a preferred arm appears.
- **Fingerprint-only replay lock:** presentation labels can alter a broad fingerprint, while material cohort changes can evade a narrow one. The explicit namespace plus lifecycle generation locks both paths.
- **New entropy for every client campaign ID:** lets a caller rename the same experiment until a preferred waitlist appears.
- **Mutable latest.json:** erases why a decision changed.
- **Outcome aggregate without identities/files:** cannot establish assignment integrity or provenance.
- **p-value-only win label:** turns underpowered noise into a claim.

## Statistical boundary

Power is precommitted from baseline, absolute MDE, alpha, and power. Small expected cells use two-sided Fisher exact. Difference intervals use the conservative Newcombe construction from Wilson arm intervals. These choices improve honesty, not external validity. Interference and non-compliance remain limitations requiring design review.

## Operational boundary

State is configurable and should live outside the plugin directory in production. `SEEDLEDGER_TRUSTED_PRODUCT_REGISTRY` may point to an access-controlled registry; the bundled registry is the reproducible submission default. The deterministic clock exists only when a separate test process sets both `SEEDLEDGER_ALLOW_TEST_CLOCK=1` and `SEEDLEDGER_TEST_NOW`; neither variable appears in production `.mcp.json` and neither is accepted in a request. The CSV adapter accepts claim IDs only and materializes immutable creator records. Access control, signed/attested exports, source authenticity, privacy retention, and legal approval remain company responsibilities.
