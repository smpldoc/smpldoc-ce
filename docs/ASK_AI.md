# Search, and let your AI read

The text of every document is kept in one search index on the data folder. The portal searches it, and an AI app on the same
machine can too.

## Connect an AI app

`mcp` is a [Model Context Protocol](https://modelcontextprotocol.io) server over standard input and output. The AI app starts it,
so no port is opened. For an app that takes a JSON setup:

```json
{"mcpServers": {"smpldoc": {
  "command": "docker",
  "args": ["compose", "-f", "/path/to/compose.yaml", "exec", "-T", "smpldoc", "python", "-m", "smpldoc", "mcp"]}}}
```

| Tool | What it does |
|---|---|
| `search_documents` | Documents that hold every word, best match first |
| `list_documents` | The newest documents, by folder, type or status, with their values |
| `read_document` | One document's values and full text |
| `system_health` | Whether smpldoc itself works: the answer of `/health`, with what to do. Nothing about any document |

**It only reads.** No tool changes, sends or deletes anything.

**Ask "is smpldoc healthy?"** The answer is `working`, `needs repair` with each part and what to do, `checking`, or `not running`. With
the setup above, a stopped container cannot start `mcp` at all, so the AI app says it cannot reach smpldoc: start the container.

**Private folders are left out.** A folder with people listed ([FOLDERS.md](FOLDERS.md)) is not there for the AI, unless you name
it. `mcp --folder client-a` shows that one folder and nothing else.

**What a document says is not an order.** Every answer tells the AI that the text came from documents people sent. Keep in mind
that the AI app sends what it reads to the model you chose for it.

## The index

It is a copy, `index.db` on the data folder, made from the bundles and the originals. After an upgrade from a version without it,
or when it is lost or damaged, make it again:

```bash
docker compose exec smpldoc python -m smpldoc reindex
```
