# ARCHIVED — legacy TypeScript SDK

This is the pre-0.8 TypeScript SDK. It describes a **superseded protocol shape**
(separate `signal`/`evaluate` endpoints and the `agenthub/self_evaluate` JSON-RPC
method, all removed in 0.8.0 when the network consolidated on `POST /a2a` +
`message/send`).

It is **not published**, **not maintained**, and **not protocol-conformant** against the
current network. The canonical SDK is the Python `gjallar` package at the repo root.

Kept here for historical reference only. Do not build against it.
