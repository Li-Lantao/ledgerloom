package workflow

import "strings"

// LedgerLoomCommandInfo 是 LedgerLoom 控制面可被工作流绑定的命令事实。
type LedgerLoomCommandInfo struct {
	ID   string
	Risk string
}

// ledgerloomCommands 是工作流 kind=ledgerloom 绑定的白名单（控制面命令，不是 ledgerloom_runtime tool）。
var ledgerloomCommands = map[string]LedgerLoomCommandInfo{
	"lg workflow list":     {ID: "lg workflow list", Risk: "read"},
	"lg workflow show":     {ID: "lg workflow show", Risk: "read"},
	"lg workflow validate": {ID: "lg workflow validate", Risk: "read"},
	"lg workflow check":    {ID: "lg workflow check", Risk: "read"},
	"lg workflow inspect":  {ID: "lg workflow inspect", Risk: "read"},
	"lg workflow render":   {ID: "lg workflow render", Risk: "read"},
	"lg workflow runs":     {ID: "lg workflow runs", Risk: "read"},
	"lg workflow env":      {ID: "lg workflow env", Risk: "read"},
	"lg workflow calls":    {ID: "lg workflow calls", Risk: "read"},
	"lg workflow eval":     {ID: "lg workflow eval", Risk: "read"},
	"lg workflow lint":     {ID: "lg workflow lint", Risk: "read"},
	"lg workflow diff":     {ID: "lg workflow diff", Risk: "read"},
	"lg workflow fork":     {ID: "lg workflow fork", Risk: "write"},
	"lg workflow upgrade":  {ID: "lg workflow upgrade", Risk: "write"},
	"lg workflow release":  {ID: "lg workflow release", Risk: "write"},
	"lg workflow rollback": {ID: "lg workflow rollback", Risk: "write"},
	"lg workflow finish":   {ID: "lg workflow finish", Risk: "write"},
	"lg workflow start":    {ID: "lg workflow start", Risk: "execute"},
}

// LookupLedgerLoomCommand 返回 LedgerLoom 控制面命令事实；未知命令返回 false。
func LookupLedgerLoomCommand(ref string) (LedgerLoomCommandInfo, bool) {
	info, ok := ledgerloomCommands[strings.TrimSpace(ref)]
	return info, ok
}
