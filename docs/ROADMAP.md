# Roadmap

What comes next, in the order it will be built. Each step is one pull request with tests first.
Status of every feature: [FEATURES.md](FEATURES.md).

## Chapter 1: the job pipeline (done)

Mail in (relay pull, Amazon SES to a bucket), a job per email, a sender trust gate, routing rules,
job moves, forwarding by SMTP, a hardened container. See [ARCHITECTURE.md](ARCHITECTURE.md).

## Chapter 2: the document bundle (now)

**Goal:** every document that arrives is turned into a **bundle**: a small set of files, in a
published and versioned format, that holds the original, everything read from it, where on the page
each thing was found, and a short card that says what the document is. Bundles live in storage you
own. An AI agent can read them through MCP, so nobody has to open the mail and retype it.

**Example:** a warehouse scans 100 delivery notes to its scanner, which emails them to your intake
address. Each one becomes a bundle. An agent asks "which delivery notes from last week mention a
short shipment?" and gets an answer from the cards, then reads the full text of only the matches.

### What a bundle holds

| File | What it is | Why |
|---|---|---|
| `manifest.json` | Format version, ids, where it came from, which engines read it, a hash of every file | Proves what is in the bundle and what made it |
| `original/` | The file exactly as received (PDF, TIFF, JPEG, PNG) | Nothing is lost; reprocess at any time |
| `text.json` | Every piece of text, with its page, position and confidence | The raw data, and where it sits on the page |
| `layout.json` | Pages, blocks, lines, tables and form fields, in reading order | Rebuild the document's content and layout without the original |
| `fields.json` | Field values (amount due, invoice number, ...), each pointing back to where it was read | The answer, with its evidence |
| `card.json` | A few hundred bytes: kind (invoice, contract, ...), category (financial, legal, ...), title, parties, dates, totals, page count, a short summary | Search thousands of documents without reading them all |

The full contract, including how versions change, is [BUNDLE_FORMAT.md](BUNDLE_FORMAT.md).

### Rules for this chapter

- **Storage is the source of truth.** The journal, originals and bundles are files in a folder or an
  S3-compatible bucket. The database is only a view of them and can be rebuilt at any time.
- **Nothing changes outside the journal.** Every change is a logged event first, and any state can be
  rebuilt, inspected as of an earlier point, and processed again (`DURABILITY.md`).
- **The original is never changed.** Everything else in a bundle can be regenerated from it.
- **Versions never lose data.** A newer format version reads every older one, and each version
  step ships with a tested upgrade and a written upgrade note.
- **Reading works offline.** The image includes a local OCR engine, so it is useful with no AI
  service at all. An AI service you choose and configure can read documents better.
- **MCP is read-only by default** and uses the same sign-in as the portal.

### Steps (one pull request each, tests first)

1. **Format v1.0** (built): `BUNDLE_FORMAT.md`, a JSON Schema per file, an example bundle, a
   validator, and `bundle-validate`.
2. **Write bundles** (built): the runner writes a bundle for every document it can read to a `BundleStore`
   (a folder today). Plain-text documents only; PDFs and images are skipped until step 3.
3. **Journal:** an append-only, hash-chained event journal on a folder, with `journal verify`
   (`DURABILITY.md`). The durability rules come before any new feature builds on unlogged writes.
4. **Every write through the journal:** the store becomes a view applied from events, ids and times are
   fixed in each event, and a test fails the build if anything changes state another way.
5. **Restore, replay and rewind:** `restore`, `replay --to SEQ`, `job-rewind` and `reprocess` as events.
6. **Bucket storage:** the journal, originals and bundles in an S3-compatible bucket, so the container
   is only a worker. A new container on the same bucket runs `restore` and carries on.
7. **Link to the relay:** pair a container with a short code instead of copying a token, and collect
   mail at the pace the relay asks for.
8. **Read PDFs and images** (built): split pages, use a PDF's own text where it has one, OCR the rest
   with Tesseract, and fill `text.json`, `layout.json` and `fields.json` with positions. PDF, TIFF, JPEG, PNG.
9. **Cards** (built): classify each document and write `card.json` from its fields and text, offline, by rules.
10. **Index:** search cards in SQLite, and a `reindex` command that rebuilds the index from storage.
11. **Upgrades:** the upgrade framework, `bundle upgrade`, and a test that every old example bundle
    upgrades to the current version with nothing lost.
12. **MCP:** read-only tools to search cards and read bundles, with a golden test of the tool list.
13. **First release:** signed image, SBOM, release notes.

### Not in this chapter

OIDC sign-in and a richer UI come in a later chapter. A first portal was pulled forward: local
accounts with a one-time setup code, admin and member roles, and localhost-only by default
([decision 0003](decisions/0003-portal-access.md)).

## Safe upgrades (next, beside chapter 2)

**Goal:** an upgrade never fails silently and can always be undone
([decision 0006](decisions/0006-upgrades-by-safe-restart.md), [UPGRADES.md](UPGRADES.md)). Every
upgrade is a short, checked restart of the signed image. One pull request each, tests first:

1. **Log lanes and error codes** (built): every log line names its lane (`engine`, `ui`, `lifecycle`),
   its part and, on a warning or error, a stable code listed in `docs/ERRORS.md`. Never mail content.
2. **Health per part** (built): `/health`, `smpldoc_component_up`, a breaker on each outside service, a
   restart of a dead portal thread, and a status line for admins.
3. **Event versions and a feature level** (built): a version on each journal event; new kinds are
   written only after the operator raises the feature level, so rollback is safe until then.
4. **`preflight`** (built): one read-only check of the operator's data with the new image, as JSON.
5. **Upgrade test in `_auto:deploy`** (built): data written by each of the last three releases is upgraded,
   checked, rolled back and checked again on every pull request.
6. **`report` and a canary** (built): a redacted support file, and a check on the first jobs after a switch.

## Later

- OIDC sign-in for the portal, and linking the relay from the browser.
- More mail sources (IMAP) and deploy guides (Cloudflare, Azure).
- Identity without keys on more clouds: Azure Blob with a managed identity, then Google Cloud Storage if
  asked for, and OIDC workload identity on Kubernetes ([IDENTITY.md](IDENTITY.md#not-built-yet)).
- Optional external services through the same ports, for example a durable workflow engine or an
  indexed document database instead of a slow-moving bucket. The free edition always works on its
  own without them.
