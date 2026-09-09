---
name: verification-gates
description: Enforce evidence-before-claims for completion, passing checks, and bug-fix statements. Use before any success or status claim.
---

# Verification Gates

## Purpose

Prevent false completion or success claims by requiring fresh verification evidence before any status statement.

## When To Use

Use this skill when:
- you are about to say work is complete, fixed, or passing;
- you are about to commit, push, or open a PR with success claims;
- you need to decide whether a bug fix or regression test is actually proven;
- you need to state what is true right now about tests, build, lint, or requirements coverage.

## When Not To Use

Do not use this skill when:
- the task is an independent review request; use `code-review`;
- the task is about evaluating received review comments; use `review-feedback`.

## Required Context

Read:
- `AGENTS.md`

Read additionally when needed:
- task requirements or plan being claimed as complete;
- the relevant local docs for the behavior under verification.

## Inputs

- The claim you want to make.
- The code or task state being verified.

## Workflow

1. Name the exact claim:
   - tests pass;
   - build succeeds;
   - bug is fixed;
   - requirements are met;
   - task is complete.
2. Identify the proving command or checklist for that claim.
3. Run the full verification command fresh.
4. Read the actual output and exit status.
   - When the command yields a `session_id`, retain it and poll that same process until it returns an `exit_code`.
   - Intermediate output, including pytest progress dots, warnings, or a subset of parametrized results, is not verification evidence.
5. Decide:
   - if the evidence supports the claim, state it with evidence;
   - if the evidence does not support the claim, state the real status instead.
6. For regression-fix claims, prefer a red-green check when feasible:
   - the symptom fails before the fix;
   - the symptom passes after the fix.
7. Reject shortcuts such as:
   - "should work";
   - "looks correct";
   - "partial check is enough";
   - "agent said success".

## Verification

Definition of done:
- the claim was mapped to a proving command or checklist;
- the verification was fresh, not inferred from older output;
- the reported status matches the evidence exactly;
- no implication of success was made without proof.

## Outputs

Return:
- the claim evaluated;
- the command or checklist used;
- the observed result;
- whether the claim is proven;
- any remaining unverified gaps.

## Bottom Line

Run the proof. Read the output. Then claim the result.
