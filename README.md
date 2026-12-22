# LedgerLoom

LedgerLoom 1.0.0 is a minimal Go Executor for invoking installed **MCP tool extensions** by dotted Tool ID, plus official tools and generic extensions.

## Architecture

```text
ledgerloom (Executor: Bootstrap + extension discovery + MCP client)
  ├─ official-tools-mcp    official Project/Workflow/Catalog/Extension tools (MCP)
  ├─ generic extensions    http / doc / mysql-test / page / runtime-tools / package-tools
  └─ third-party MCP extensions
```

- Executor only links `internal/executor`, `internal/mcpclient`, `internal/version`.
- `official-tools/` is an independent Go module and standalone MCP server binary.
- Tool and Workflow packages use the standard zip **LedgerLoom Package** format: `SKILL.md` + `package.json` + `checksums.json` + `workflows/` and/or `extensions/`.
- `SKILL.md` is an optional Agent semantic entry; LedgerLoom does not automatically install itself into any Agent Skill registry. Open an Agent conversation in your `~/LedgerLoom` workspace directory, or explicitly opt into Agent Skill integration.

## Build

```bash
make build
make check
```

## License

Licensed under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE). See [NOTICE](NOTICE).
