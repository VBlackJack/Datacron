# Freshness contract v1

**English** | [Français](../fr/freshness-contract-v1.md)

## `freshness-contract-v1`

This contract defines the hash of a Markdown note. The input is the exact ordered byte
sequence returned by a successful binary read of the file. The algorithm is SHA-256 and the
output is a 64-character lowercase ASCII hexadecimal string. There is no normalization: no
line-ending conversion, no BOM stripping, no text re-encoding, no adding or removing of the
trailing newline, no Unicode normalization. The normative boundary is `bytes -> hash`; the
Datacron reference implementation is `sha256_bytes(path.read_bytes())`.

`get_note` returns this digest under `note_content_hash` and keeps `content_hash` as a
compatible alias. It also returns `content_hash_contract` with the value
`freshness-contract-v1`. An autonomous consumer can apply this specification locally: Cortex
never calls Datacron at runtime to decide its own freshness. This content-hash contract is
unrelated to the `freshness` review verdict that `get_note`, `recall`, `search_text`, and
`session_context` return when the vault declares review windows.

The shared manifest `tests/fixtures/freshness-contract-v1.json` contains the Base64 vectors
for LF, CRLF, BOM, and Unicode NFD. The tests write them in binary before hashing.

## MCP index freshness window

Index-backed reads (`search_text`, `search_regex`, and `get_backlinks`) trigger
repair-on-read at most once per interval. `DATACRON_REPAIR_MIN_INTERVAL_SECONDS` configures
that interval and defaults to 30 seconds. Between sweeps, these tools serve the current
index: a change made outside Datacron can therefore remain invisible until the first
index-backed read after the interval expires. Setting the value to `0` restores a sweep
before every index-backed read.

This window does not apply to writes made through Datacron tools: their reconcile remains
synchronous and the change is indexed before the tool responds. It also does not apply to
`get_health`, which exhaustively reads the vault and index on every call to provide an exact
point-in-time diagnosis.

## Derived chunk hash

For a read by `chunk_id`, `get_note` also returns `chunk_content_hash`: the already-indexed
`content_hash` of the chunk, computed from `chunk.content.encode("utf-8")`. The chunk is
derived from parsing; this digest is not that of a slice of source bytes.

## `sha256-path-content-hash-rollup-v1`

`vault_checksum` is a separate, unchanged contract. It computes a SHA-256 rollup of the
sorted relative paths and the already-computed note hashes: UTF-8 path, NUL, ASCII hash, then
LF. It serves as a point-in-time vault checksum, not as the hash of a single note.
