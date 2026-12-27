---
status: proposed
date: 2026-12-27
deciders: infamousrusty
---

# 0052. Define the records of the radio platform once, as classes

## Context and problem statement

The platform exchanges sixteen kinds of record between services, nodes, the browser
and other programs. The app's contracts are written twice, as a class and as a JSON
Schema by hand, and a test holds the two together for as long as someone extends it.

## Decision drivers

- The check in the program and the published schema must not be able to differ.
- Every boundary refuses what it does not know how to read.
- Few dependencies, because this code runs in every process.

## Considered options

1. **Classes with msgspec, and JSON Schemas generated from them.**
2. Pydantic, which does the same.
3. Schemas by hand and classes generated from them.
4. Classes and schemas by hand, as in the app.

## Decision outcome

Chosen option: 1. msgspec has no dependencies, checks while it decodes, and makes the
schema from the same annotations. Pydantic would do, with four more packages.

The rules of [0024](0024-contract-versioning.md) hold, with one addition: between
services an unknown field is ignored, and the public interface refuses it.

The app keeps its own contracts. Nothing is imported from `bridge/`, and one test
compares the two formats that both use: the device id and the form of an error code.

### Consequences

- Good: a rule is written once and holds in the program and in the schema.
- Good: rules between two fields are in the class as well, where the schema cannot
  express them.
- Bad / trade-off: a record built in code is checked when it is written, not when it
  is built. Writing reads the result back, so nothing leaves that nobody could read.
- Security impact: one strict check at every boundary; a refusal never repeats the
  value.

## More information

- [Data schemas](../../sdr/DATA_SCHEMAS.md)
