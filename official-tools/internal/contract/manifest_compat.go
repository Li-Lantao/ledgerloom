package contract

import (
	"encoding/json"
	"path/filepath"
	"strings"
	"time"
)

// legacyRunScriptManifest 是历史版执行面（改名前的 `run`）写出的旧格式 manifest。
// 新版本已改为同时写 LedgerLoom schema v1；这里只负责读侧兼容，避免历史执行记录在
// `lg project runs` 中消失。
type legacyRunScriptManifest struct {
	Schema    int    `json:"schema"`
	Command   string `json:"command"`
	StartedAt int64  `json:"startedAt"`
	ElapsedMs int64  `json:"elapsedMs"`
	ExitCode  *int   `json:"exitCode"`
	TimedOut  bool   `json:"timedOut"`
	Script    struct {
		Path string   `json:"path"`
		Argv []string `json:"argv"`
		Cwd  string   `json:"cwd"`
	} `json:"script"`
	Repos struct {
		CwdHead string `json:"cwdHead"`
	} `json:"repos"`
}

// ManifestFromLegacyRunScript 把历史 `run.script` manifest 适配为 LedgerLoom Manifest。
// 只识别 `schema=1 + command=run.script + startedAt + exitCode` 的旧格式；
// 其余数据（如 CLI --evidence-dir 的命令证据）不是一次 run，返回 ok=false。
func ManifestFromLegacyRunScript(data []byte, runID, reqID string) (*Manifest, bool) {
	var legacy legacyRunScriptManifest
	if err := json.Unmarshal(data, &legacy); err != nil {
		return nil, false
	}
	if legacy.Schema != 1 || legacy.Command != "run.script" || legacy.StartedAt <= 0 ||
		legacy.ExitCode == nil {
		return nil, false
	}
	task := strings.TrimSuffix(filepath.Base(legacy.Script.Path), filepath.Ext(legacy.Script.Path))
	if task == "" || task == "." {
		task = "run.script"
	}
	if runID == "" {
		runID = "legacy-" + time.Unix(legacy.StartedAt, 0).Format("20060102-150405")
	}
	if reqID == "" {
		reqID = "unknown"
	}
	started := time.Unix(legacy.StartedAt, 0)
	ended := started.Add(time.Duration(legacy.ElapsedMs) * time.Millisecond)
	status := RunSuccess
	exitCode := *legacy.ExitCode
	if legacy.TimedOut {
		status = RunFailed
		exitCode = 124
	} else if exitCode != 0 {
		status = RunFailed
	}
	m := &Manifest{
		SchemaVersion: SchemaVersion,
		RunID:         runID,
		ReqID:         reqID,
		Task:          task,
		Status:        status,
		StartedAt:     started.Format(time.RFC3339),
		EndedAt:       ended.Format(time.RFC3339),
		DurationS:     float64(legacy.ElapsedMs) / 1000.0,
		ExitCode:      exitCode,
		Command:       legacy.Command,
		Cwd:           legacy.Script.Cwd,
		GitCommit:     legacy.Repos.CwdHead,
		Stdout:        "stdout.log",
		Stderr:        "stderr.log",
	}
	return m, m.Validate() == nil
}
