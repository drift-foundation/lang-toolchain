# Finding: Copy is inferred from field shapes; handles, transactions and atomics are silently copyable

LANGUAGE_BUG class (spec §4.2 says every type is move-only by default; the compiler derives `Copy` for any struct
or variant whose fields are all non-String scalars). Owner decisions 3, 4 and 5 of the Copy contract
(2026-12-24, record in `work/finding-copy-contract/`, examples run in `work/finding-copy-contract/examples/`).

## Observed (main 9a694107, 0.40.0, 2026-12-24)

- `struct Conn { id: Int }` (no `Copy` impl): `val b = conn;` compiles; closing `conn` leaves `b` "live"
  (`examples/a_conn_handle.drift`: "CONNECTION ALREADY CLOSED", then a double close).
- `implement core.Copy` + `implement core.Destructible` on one type is accepted; `destroy` runs once per copy:
  the first by-value call closes the resource (`examples/b_copy_plus_destructor.drift`).
- Implicitly `Copy` today without declaring it (Confirmed by reading the declarations):
  - `std.net` `TcpStream`, `TcpListener`, `UdpSocket` (`{ fd: Int }`, `close(&self)`): a copy can outlive a
    close, and the fd number can be reused by a new socket.
  - `lang.atomic` / `std.sync` `AtomicInt`, `AtomicBool`, `AtomicUint`, `AtomicUint64`: a copy is an
    independent cell; updates through it are lost.
  - drift-query `WriteTxn` / `ReadTxn` (`{ id, owner }`): `commit_write(txn: WriteTxn)` is meant to consume, but
    the caller keeps a usable copy.
- `std.ffi.ReleasedCBytes { ptr, len }` declares `Copy` but is an owning token (`cbytes_free(b: ReleasedCBytes)`
  frees it): copy + free twice is a double free.

## Code paths (Confirmed, at 9a694107)

- `lang/driftc/core/types_core.py` `TypeTable.copy_status` → `_is_copy_structural` (struct and variant arms) and
  `_field_propagates_structural_copy`: the structural derivation to remove (fieldless variants keep it).
- Declared-impl path: the trait query in `copy_status` (`_copy_query`); `implement Copy` validation pinned by
  `lang/tests/driver/test_copy_impl_noncopy_field_rejected.py`.
- `BitCopy` (memcpy fast paths) is a separate predicate and is not part of this change.

## Owner decisions (2026-12-24)

- **3:** a `Destructible` type is never `Copy`; declaring both is an error.
- **4:** `Copy` only by declaration; a variant with no fields in any alternative is `Copy` automatically.
- **5:** test for a declared `Copy`: "can any operation release, close, free or consume what it names?" No →
  non-owning view, stays `Copy` (stdio and configured streams, `Executor`, `BlockingExecutor`, `CArgv`,
  `Handle<T>`, `RefToken<T>`, `mem.Ptr<T>`). Yes → owning token, move-only (`ReleasedCBytes`).
- Spec wording approved: in `JOB.md`.

## Undeclared, field-derived Copy types today (static scan, approximate; generic types skipped)

Counts: stdlib ~39, `lang/tests` ~210 (fixtures), downstream ~70 (about half in tests/archive). The downstream
repos are not in a worker's checkout; this list is for the owner and the release notes.

== stdlib: {'variant': 1, 'variant-fieldless': 4, 'struct': 32, 'struct-fieldless': 2}
  - struct `AtomicBool` (lang/atomic.drift)
  - struct `AtomicBool` (std/sync/sync.drift)
  - struct `AtomicInt` (lang/atomic.drift)
  - struct `AtomicInt` (std/sync/sync.drift)
  - struct `AtomicUint` (lang/atomic.drift)
  - struct `AtomicUint` (std/sync/sync.drift)
  - struct `AtomicUint64` (lang/atomic.drift)
  - struct `AtomicUint64` (std/sync/sync.drift)
  - struct `Base32Decoder` (std/codec/codec.drift)
  - struct `Base64Decoder` (std/codec/codec.drift)
  - struct `CivilDate` (std/time/time.drift)
  - struct `Date` (std/time/time.drift)
  - struct `DefaultBuildHasher` (std/core/hash.drift)
  - struct `DefaultHasher` (std/core/hash.drift)
  - struct `EpochDomain` (std/sync/sync.drift)
  - struct `EpochParticipant` (std/sync/sync.drift)
  - struct `ExecutorPolicyBuilder` (std/concurrent/concurrent.drift)
  - struct `FileOpenOptions` (std/io/io.drift)
  - struct `GlobalRegistry` (std/runtime/runtime.drift)
  - struct `HashMapFindResult` (std/containers/array.drift)
  - struct `HexDecoder` (std/codec/codec.drift)
  - struct `Instant` (std/time/time.drift)
  - struct `JsonConfigBuilder` (std/json/json.drift)
  - struct `NoContextResolver` (std/log/log.drift)
  - struct `PollEntry` (std/io/io.drift)
  - struct `PollReady` (std/io/io.drift)
  - struct `Scope` (std/concurrent/concurrent.drift)
  - struct `TcpListener` (std/net/net.drift)
  - struct `TcpStream` (std/net/net.drift)
  - struct `ThreadRegistry` (std/runtime/runtime.drift)
  - struct `TreeMapFindResult` (std/containers/array.drift)
  - struct `UdpSocket` (std/net/net.drift)
  - struct `UtcTimestamp` (std/time/time.drift)
  - struct `Uuid` (std/uuid/uuid.drift)
  - variant `CStringError` (std/ffi/ffi.drift)
  - variant `FileKind` (std/fs/fs.drift)
  - variant `IoInterest` (std/io/io.drift)
  - variant `ProcessSignal` (std/concurrent/concurrent.drift)
  - variant `SaturationPolicy` (std/concurrent/concurrent.drift)
== drift-workflows: {'variant-fieldless': 12, 'variant': 2, 'struct': 2, 'struct-fieldless': 1}
  - struct `AppLogResolver` (microflows/runner/src/logging.drift)
  - struct `ReconcileBudget` (microflows/runner/src/runner.drift)
  - struct `Transition` (microflows/packages/microflows/src/state.drift)
  - variant `AdmissionState` (microflows/runner/src/runner.drift)
  - variant `CallHintRefreshOutcome` (microflows/packages/microflows/src/host.drift)
  - variant `CheckpointPendingDeferOutcome` (microflows/packages/microflows/src/host.drift)
  - variant `ChildTerminalNotifyOutcome` (microflows/packages/microflows/src/host.drift)
  - variant `CreateOutcome` (microflows/packages/microflows/src/host.drift)
  - variant `Disposition` (microflows/packages/microflows/src/state.drift)
  - variant `ExecutionDirection` (microflows/packages/microflows/src/state.drift)
  - variant `HeartbeatOutcome` (microflows/packages/microflows/src/host.drift)
  - variant `LoopKind` (microflows/runner/src/ir.drift)
  - variant `OperationPendingDeferOutcome` (microflows/packages/microflows/src/host.drift)
  - variant `ReleaseOutcome` (microflows/packages/microflows/src/host.drift)
  - variant `TransitionCause` (microflows/packages/microflows/src/state.drift)
  - variant `WorkEvent` (singular/drift/packages/singular/src/gateway.drift)
  - variant `WorkflowState` (microflows/packages/microflows/src/state.drift)
== drift-query: {'struct': 21, 'struct-fieldless': 3}
  - struct `Box` (test/dqc/repro/CONTROL-simple-mutexguard-LINKS.drift)
  - struct `DeleteEffect` (src/dqc/effects.drift)
  - struct `FailState` (test/dqc/blocking_exec_test.drift)
  - struct `FaultSource` (test/dqc/engine_source_test.drift)
  - struct `FaultSource` (test/dqc/runtime_test.drift)
  - struct `FindResult` (test/dqc/txwrite_test.drift)
  - struct `InsertAnyEffect` (src/dqc/effects.drift)
  - struct `InsertEffect` (src/dqc/effects.drift)
  - struct `IntCell` (test/dqc/storage_test.drift)
  - struct `Mem` (archive/lmdb-engine-poc/bug2/repro_A_dispatch_optional_PASS.drift)
  - struct `Mem` (archive/lmdb-engine-poc/bug2/repro_B_driver_callback_PASS.drift)
  - struct `Mem` (archive/lmdb-engine-poc/bug2/repro_C_mutex_backed_PASS.drift)
  - struct `Mem` (archive/lmdb-engine-poc/bug2/repro_E_two_return_paths_PASS.drift)
  - struct `OneRowSource` (test/dqc/engine_source_test.drift)
  - struct `ReadTxn` (archive/lmdb-engine-poc/src/storage.drift)
  - struct `ReadTxn` (src/dqc/storage.drift)
  - struct `UintCell` (test/dqc/storage_test.drift)
  - struct `UpdateEffect` (src/dqc/effects.drift)
  - struct `Version` (src/dqc/ingest.drift)
  - struct `VersionRec` (src/dqc/source.drift)
  - struct `Workspace` (archive/lmdb-engine-poc/src/workspace.drift)
  - struct `WorkspaceError` (archive/lmdb-engine-poc/src/workspace.drift)
  - struct `WriteTxn` (archive/lmdb-engine-poc/src/storage.drift)
  - struct `WriteTxn` (src/dqc/storage.drift)
== drift-mariadb-client: {'variant-fieldless': 2, 'struct': 18}
  - struct `ColumnCountDecoded` (packages/mariadb-wire-proto/src/lib.drift)
  - struct `Counter` (packages/mariadb-rpc/tests/spike/repro_keepalive_arc_struct_test.drift)
  - struct `Counter` (packages/mariadb-rpc/tests/spike/repro_keepalive_with_rpc_import_test.drift)
  - struct `FakeConnection` (packages/mariadb-rpc/tests/unit/connect_state_handoff_nonnetwork_shape_test.drift)
  - struct `FakeSession` (packages/mariadb-rpc/tests/unit/connect_state_handoff_nonnetwork_shape_test.drift)
  - struct `LenEncIntDecoded` (packages/mariadb-wire-proto/src/packet/lenenc.drift)
  - struct `LocalCounter` (packages/mariadb-rpc/tests/spike/keepalive_probes_test.drift)
  - struct `PacketHeader` (packages/mariadb-wire-proto/src/types.drift)
  - struct `PingCounter` (packages/mariadb-rpc/tests/e2e/live_managed_smoke_test.drift)
  - struct `PoolEventCounter` (packages/mariadb-rpc/tests/e2e/pool_idle_close_recycle_test.drift)
  - struct `ReconnectCounter` (packages/mariadb-rpc/tests/e2e/managed_idle_close_recycle_test.drift)
  - struct `ReproConnection` (packages/mariadb-rpc/src/internal/repro_state_handoff.drift)
  - struct `ReproConnection` (packages/mariadb-rpc/src/internal/repro_state_handoff_noncopypayload.drift)
  - struct `ReproSession` (packages/mariadb-rpc/src/internal/repro_state_handoff.drift)
  - struct `ReproState` (packages/mariadb-rpc/src/internal/repro_state_handoff.drift)
  - struct `ReproState` (packages/mariadb-rpc/src/internal/repro_state_handoff_noncopypayload.drift)
  - struct `SessionState` (packages/mariadb-rpc/tests/unit/connect_state_handoff_nonnetwork_shape_test.drift)
  - struct `WireSessionState` (packages/mariadb-wire-proto/src/types.drift)
  - variant `FirstResponseRoute` (packages/mariadb-wire-proto/src/decode/resultset.drift)
  - variant `RpcCommitErrorKind` (packages/mariadb-rpc/src/lib.drift)
== drift-web: {'struct': 8}
  - struct `AppTag` (tests/consumer/rest_throws_implicit_wrap_test.drift)
  - struct `JwtVerifyPolicy` (packages/web-jwt/src/model.drift)
  - struct `JwtVerifyPolicyBuilder` (packages/web-jwt/src/model.drift)
  - struct `Parsed` (packages/web-rest/tests/unit/repro_if_bool_field.drift)
  - struct `RouteGroup` (packages/web-rest/src/app.drift)
  - struct `SignOptions` (packages/web-jwt/src/model.drift)
  - struct `TypeA` (packages/web-rest/tests/unit/context_slot_test.drift)
  - struct `TypeC` (packages/web-rest/tests/unit/context_slot_test.drift)
== drift-net-tls: {}
