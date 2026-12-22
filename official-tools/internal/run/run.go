// Package run 实现受管执行：解析 entrypoint 命令（不经 shell）、建 run 目录、
// 注入 WS_* 环境变量、捕获 stdout/stderr、合并 result.json、写 manifest.json。
//
// 参数规则（2026-12-02 定，见 docs/design/control-plane.md §5.1）：
//   - cmd 先按 shell 风格分词成 argv，再替换占位符；
//   - `{args}` 必须独立成 token，替换为 `--` 后的全部参数；
//   - 未写占位符却传参、或占位符与其他字符粘连 → 报错。
package run

import (
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"time"
	"unicode"

	"ledgerloom-official-tools/internal/contract"
)

// Options 描述一次受管运行。
type Options struct {
	Workspace string
	ReqID     string
	ReqDir    string
	Task      string
	Docs      []string // 需求文档绝对路径（注入 WS_DOCS）
	Command   string
	Args      []string
	Stdout    io.Writer // 可选：同时把子进程输出透传到终端
	Stderr    io.Writer
	ExtraEnv  []string // 追加的环境变量（KEY=VALUE）
	Now       func() time.Time
}

// Result 是一次运行的结果与落盘位置。
type Result struct {
	RunID        string
	RunDir       string
	ManifestPath string
	Manifest     *contract.Manifest
}

// SplitCommand 按 shell 风格把命令串切成 argv（不展开变量、不执行管道）。
func SplitCommand(s string) ([]string, error) {
	var (
		tokens  []string
		cur     strings.Builder
		has     bool
		single  bool
		double  bool
		escaped bool
	)
	flush := func() {
		if has {
			tokens = append(tokens, cur.String())
			cur.Reset()
			has = false
		}
	}
	for _, r := range s {
		if escaped {
			cur.WriteRune(r)
			escaped = false
			has = true
			continue
		}
		switch {
		case r == '\\' && !single:
			escaped = true
		case r == '\'' && !double:
			single = !single
			has = true
		case r == '"' && !single:
			double = !double
			has = true
		case unicode.IsSpace(r) && !single && !double:
			flush()
		default:
			cur.WriteRune(r)
			has = true
		}
	}
	if escaped {
		return nil, errors.New("命令末尾有未完成的转义符")
	}
	if single || double {
		return nil, errors.New("命令存在未闭合的引号")
	}
	flush()
	if len(tokens) == 0 {
		return nil, errors.New("命令为空")
	}
	return tokens, nil
}

// ApplyArgs 把 `{args}` 占位替换为 args。
func ApplyArgs(tokens, args []string) ([]string, error) {
	out := make([]string, 0, len(tokens)+len(args))
	replaced := false
	for _, t := range tokens {
		if !strings.Contains(t, "{args}") {
			out = append(out, t)
			continue
		}
		if t != "{args}" {
			return nil, fmt.Errorf("占位符 {args} 必须独立成 token，当前为 %q", t)
		}
		if replaced {
			return nil, errors.New("命令中只能出现一个 {args}")
		}
		out = append(out, args...)
		replaced = true
	}
	if len(args) > 0 && !replaced {
		return nil, errors.New("命令未包含 {args}，但提供了参数")
	}
	return out, nil
}

// Execute 执行一次受管运行并写 manifest.json。
func Execute(ctx context.Context, opt Options) (*Result, error) {
	now := time.Now
	if opt.Now != nil {
		now = opt.Now
	}
	tokens, err := SplitCommand(opt.Command)
	if err != nil {
		return nil, err
	}
	argv, err := ApplyArgs(tokens, opt.Args)
	if err != nil {
		return nil, err
	}

	started := now()
	runID := fmt.Sprintf("%s-%s-%s", started.Format("20060102-1504"), sanitize(opt.Task), randomHex(2))
	runDir := filepath.Join(opt.ReqDir, "var", "runs", runID)
	if err := os.MkdirAll(runDir, 0o755); err != nil {
		return nil, err
	}
	manifestPath := filepath.Join(runDir, "manifest.json")

	manifest := &contract.Manifest{
		SchemaVersion: contract.SchemaVersion,
		RunID:         runID,
		ReqID:         opt.ReqID,
		Task:          opt.Task,
		Status:        contract.RunRunning,
		StartedAt:     started.Format(time.RFC3339),
		Command:       strings.Join(argv, " "),
		Stdout:        "stdout.log",
		Stderr:        "stderr.log",
	}
	if rel, err := filepath.Rel(opt.Workspace, opt.ReqDir); err == nil {
		manifest.Cwd = filepath.ToSlash(rel)
	} else {
		manifest.Cwd = opt.ReqDir
	}
	manifest.Host, _ = os.Hostname()
	manifest.GitCommit = gitCommit(ctx, opt.ReqDir)
	if err := writeManifest(manifestPath, manifest); err != nil {
		return nil, err
	}

	stdoutFile, err := os.Create(filepath.Join(runDir, "stdout.log"))
	if err != nil {
		return nil, err
	}
	defer func() { _ = stdoutFile.Close() }()
	stderrFile, err := os.Create(filepath.Join(runDir, "stderr.log"))
	if err != nil {
		return nil, err
	}
	defer func() { _ = stderrFile.Close() }()

	stdoutDst := io.Writer(stdoutFile)
	stderrDst := io.Writer(stderrFile)
	if opt.Stdout != nil {
		stdoutDst = io.MultiWriter(stdoutFile, opt.Stdout)
	}
	if opt.Stderr != nil {
		stderrDst = io.MultiWriter(stderrFile, opt.Stderr)
	}

	cmd := exec.CommandContext(ctx, argv[0], argv[1:]...)
	cmd.Dir = opt.ReqDir
	cmd.Stdout = stdoutDst
	cmd.Stderr = stderrDst
	cmd.Env = append(os.Environ(), opt.ExtraEnv...)
	cmd.Env = append(cmd.Env,
		"WS_ROOT="+opt.Workspace,
		"WS_DOCS="+strings.Join(opt.Docs, string(os.PathListSeparator)),
		"WS_REQ_ID="+opt.ReqID,
		"WS_REQ_PATH="+opt.ReqDir,
		"WS_RUN_ID="+runID,
		"WS_RUN_DIR="+runDir,
		"WS_TASK="+opt.Task,
		"PWD="+opt.ReqDir,
	)

	exitCode := 0
	runErr := cmd.Run()
	if runErr != nil {
		var exitErr *exec.ExitError
		if errors.As(runErr, &exitErr) {
			exitCode = exitErr.ExitCode()
		} else {
			exitCode = -1
			fmt.Fprintf(stderrDst, "启动失败: %v\n", runErr)
		}
	}
	ended := now()
	manifest.EndedAt = ended.Format(time.RFC3339)
	manifest.DurationS = ended.Sub(started).Seconds()
	manifest.ExitCode = exitCode

	res, raw := readResult(runDir)
	if res != nil {
		manifest.Summary = res.Summary
		manifest.Result = raw
	}
	switch {
	case exitCode != 0:
		manifest.Status = contract.RunFailed
	case res != nil && res.Status == contract.ResultFailed:
		manifest.Status = contract.RunFailed
	case res != nil && res.Status == contract.ResultPartial:
		manifest.Status = contract.RunPartial
	default:
		manifest.Status = contract.RunSuccess
	}
	manifest.Artifacts = collectArtifacts(runDir)
	if err := writeManifest(manifestPath, manifest); err != nil {
		return nil, err
	}
	return &Result{RunID: runID, RunDir: runDir, ManifestPath: manifestPath, Manifest: manifest}, nil
}

func readResult(runDir string) (*contract.Result, json.RawMessage) {
	path := filepath.Join(runDir, "result.json")
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, nil
	}
	var r contract.Result
	if err := json.Unmarshal(data, &r); err != nil {
		return nil, nil
	}
	if err := r.Validate(); err != nil {
		return nil, nil
	}
	return &r, json.RawMessage(data)
}

func collectArtifacts(runDir string) []contract.Artifact {
	var artifacts []contract.Artifact
	_ = filepath.Walk(runDir, func(path string, info os.FileInfo, err error) error {
		if err != nil || info == nil || info.IsDir() {
			return nil
		}
		rel, err := filepath.Rel(runDir, path)
		if err != nil {
			return nil
		}
		rel = filepath.ToSlash(rel)
		if rel == "manifest.json" {
			return nil
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return nil
		}
		sum := sha256.Sum256(data)
		artifacts = append(artifacts, contract.Artifact{
			Path:   rel,
			Bytes:  int64(len(data)),
			SHA256: hex.EncodeToString(sum[:]),
		})
		return nil
	})
	sort.Slice(artifacts, func(i, j int) bool { return artifacts[i].Path < artifacts[j].Path })
	return artifacts
}

func gitCommit(ctx context.Context, dir string) string {
	cctx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	out, err := exec.CommandContext(cctx, "git", "-C", dir, "rev-parse", "--short", "HEAD").Output()
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(out))
}

func writeManifest(path string, m *contract.Manifest) error {
	data, err := json.MarshalIndent(m, "", "  ")
	if err != nil {
		return err
	}
	data = append(data, '\n')
	tmp, err := os.CreateTemp(filepath.Dir(path), ".manifest-*.json")
	if err != nil {
		return err
	}
	name := tmp.Name()
	defer func() { _ = os.Remove(name) }()
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return err
	}
	if err := tmp.Close(); err != nil {
		return err
	}
	if err := os.Chmod(name, 0o644); err != nil {
		return err
	}
	return os.Rename(name, path)
}

func sanitize(task string) string {
	var b strings.Builder
	for _, r := range strings.ToLower(task) {
		if (r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') || r == '-' || r == '_' {
			b.WriteRune(r)
		} else {
			b.WriteRune('-')
		}
	}
	out := strings.Trim(b.String(), "-")
	if out == "" {
		return "run"
	}
	return out
}

func randomHex(n int) string {
	buf := make([]byte, n)
	if _, err := rand.Read(buf); err != nil {
		return "0000"
	}
	return hex.EncodeToString(buf)
}
