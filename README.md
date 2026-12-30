# LedgerLoom

LedgerLoom 1.1.4 is a minimal Go Executor for invoking installed **MCP tool extensions** by dotted Tool ID, plus official tools and generic extensions.

## Architecture

```text
ledgerloom (Executor: Bootstrap + extension discovery + MCP client)
  ├─ official-tools-mcp    official Project/Workflow/Catalog/Extension tools (MCP)
  ├─ generic extensions    http / doc / mysql-test / page / runtime-tools / package-tools
  └─ third-party MCP extensions
```

- Executor only links `internal/executor`, `internal/mcpclient`, `internal/version`.
- `official-tools/` is an independent Go module and standalone MCP server binary.
- The official MCP surface exposes 37 management tools across `project.*`, `workflow.*`, `catalog.*`, and `extension.list`, including `workflow.check-decomposition` for validating Skill graduation plans.
- Tool and Workflow packages use the standard zip **LedgerLoom Package** format: `SKILL.md` + `package.json` + `checksums.json` + `workflows/` and/or `extensions/`.
- `SKILL.md` is an optional Agent semantic entry; LedgerLoom does not automatically install itself into any Agent Skill registry. Open an Agent conversation in your `~/LedgerLoom` workspace directory, or explicitly opt into Agent Skill integration.

## Build

```bash
make build
make check
```

## License

LedgerLoom is source-available under the **MIT + NO CLAUDE License (MITNC-1.0)**, SPDX identifier `LicenseRef-MITNC-1.0` — MIT-style permissive terms for everyone except Anthropic, PBC and its affiliates, as defined in the license text. See [LICENSE](LICENSE) and [NOTICE](NOTICE). MITNC-1.0 is a source-available custom license, not an OSI-approved open-source license; third-party assets remain under their own terms.
