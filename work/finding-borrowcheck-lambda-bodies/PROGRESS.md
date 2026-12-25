# Progress

## Research Job: diagnosis ahead of the implementation

Brief: `RESEARCH-JOB.md`. Result: `DIAGNOSIS.md`. State: revised after the first review, awaiting review. Only these two
files are added: no compiler, test, spec or version change.

- Source commit `9f5ba89a242d4b0a9bc8868929fd5c590dbd54a6`.
- All cases in `FINDING.md` reproduce. Programs and commands are in `DIAGNOSIS.md` (section 1 and the appendix).
- The prototype ran on an export of the source commit under `$TMPDIR`, never in this checkout. Its patch and all logs
  are attached to the proposal.
- Refactor-trigger scan: whole registry read, no entry fires (`DIAGNOSIS.md` section 5).

| Check | Result |
|---|---|
| Rows 1-20 and 22, source commit | all accepted; results as in the table |
| Rows 1-20 and 22, prototype | every bad body reported except 2, 7 and 22; `fn_pointer` covers 7; 2 and 22 are Open 1 |
| Row 21 (valid) | source commit: 2 destroys; prototype: rc=3, 1 destroy |
| Row 23 | source commit: accepted, 2 destroys; prototype: rejected |
| Row G, alone in its program | accepted on both; still a gap (Open 2) |
| `accepted`, 19 valid cases | same exit codes and destroy counts on both |
| Stdlib as a package (a1, `minimal`, `nested_nonretaining`) | source commit: accepted, accepted, wrongly rejected; prototype: rejected, rejected, runs 22 |
| Corpus | 53 programs (45 e2e, 6 examples, 2 for the stdlib text lambdas) compiled through lowering with the prototype: 125 lambda bodies checked, no diagnostic |
| Gate, source commit | `sh tools/baton/verify.sh`: 57 collected, 57 passed, rc=0 |
| Gate, this candidate | `sh tools/baton/verify.sh`: 57 collected, 57 passed, rc=0 |

Not run: the full suite, the full e2e corpus, memcheck and ASAN (commands for the owner in `DIAGNOSIS.md` section 7).

### Changes after the first review

- The programs and scripts moved out of this folder; what the diagnosis needs is now inside it.
- Row 21 is valid under the spec (§10.4, §11.5, §22.2.1). The proposed fix now captures by move for a by-value `match`,
  so row 21 is a positive test and row 23 a negative one. The former third open question is closed.
- Row G was measured in a program of its own.
- Package claims name only the cases that were run. a1 was rerun that way and its log kept.
- Corrected: `accepted` case 13 (was 12); which planned tests fail today; the gate time.

For the owner: two open questions (`DIAGNOSIS.md` section 6), and four separate defects that need findings of their own
(section 8). A1 comes first: an immediate lambda destroys a value it only borrowed.
