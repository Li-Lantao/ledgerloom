// Command ledgerloom is the minimal LedgerLoom Executor: Bootstrap + extension discovery + MCP client.
package main

import (
	"os"

	"ledgerloom/internal/executor"
)

func main() { os.Exit(executor.Run(os.Args[1:], os.Stdout, os.Stderr)) }
