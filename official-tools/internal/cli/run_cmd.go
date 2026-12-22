package cli

import (
	"context"
	"flag"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/run"
)

// isDir 判断路径是否为目录（不存在/无权限都为 false）。
func isDir(path string) bool {
	st, err := os.Stat(path)
	return err == nil && st.IsDir()
}

// pythonLibPath 定位执行面 L1，按顺序取第一个存在的目录：
//  1. $LEDGERLOOM_PY_LIB
//  2. 可执行文件向上找 py/ledgerloom_runtime（dist/ 解压目录与源码仓都命中）
//  3. $LEDGERLOOM_PREFIX/{current/,}py/ledgerloom_runtime（自定义安装前缀）
//  4. PATH 里的 ledgerloom_runtime 入口（软链到 versions/<v> 时）解析后的目录
//  5. 历史默认位置 ~/projects/LedgerLoom/py/ledgerloom_runtime（开发兜底）
func (a *App) pythonLibPath() string {
	if v := os.Getenv("LEDGERLOOM_PY_LIB"); v != "" {
		return v
	}
	if exe, err := os.Executable(); err == nil {
		if resolved, err := filepath.EvalSymlinks(exe); err == nil {
			exe = resolved
		}
		dir := filepath.Dir(exe)
		for i := 0; i < 8; i++ {
			cand := filepath.Join(dir, "py", "ledgerloom_runtime")
			if isDir(cand) {
				return cand
			}
			parent := filepath.Dir(dir)
			if parent == dir {
				break
			}
			dir = parent
		}
	}
	if prefix := os.Getenv("LEDGERLOOM_PREFIX"); prefix != "" {
		for _, cand := range []string{
			filepath.Join(prefix, "current", "py", "ledgerloom_runtime"),
			filepath.Join(prefix, "py", "ledgerloom_runtime"),
		} {
			if isDir(cand) {
				return cand
			}
		}
	}
	if p, err := exec.LookPath("ledgerloom_runtime"); err == nil {
		if resolved, err := filepath.EvalSymlinks(p); err == nil {
			p = resolved
		}
		if cand := filepath.Dir(p); isDir(cand) {
			return cand
		}
	}
	if home, err := os.UserHomeDir(); err == nil {
		cand := filepath.Join(home, "projects", "LedgerLoom", "py", "ledgerloom_runtime")
		if isDir(cand) {
			return cand
		}
	}
	return ""
}

// runEnv 返回传给执行脚本的额外环境（WS_LEDGERLOOM_RUNTIME + PYTHONPATH）。
func (a *App) runEnv() []string {
	tk := a.pythonLibPath()
	if tk == "" {
		return nil
	}
	env := []string{"WS_LEDGERLOOM_RUNTIME=" + tk}
	pyPath := tk
	if old := os.Getenv("PYTHONPATH"); old != "" {
		pyPath = tk + string(os.PathListSeparator) + old
	}
	return append(env, "PYTHONPATH="+pyPath)
}

// cmdRun 执行受管运行：lg run <req> <task> [--yes] [--cmd CMD] [-- args...]
func (a *App) cmdRun(args []string) int {
	if _, ok := a.requireWorkspace(); !ok {
		return ExitRuntime
	}
	sep := -1
	for i, v := range args {
		if v == "--" {
			sep = i
			break
		}
	}
	left := args
	var taskArgs []string
	if sep >= 0 {
		left = args[:sep]
		taskArgs = args[sep+1:]
	}

	fs := flag.NewFlagSet("run", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	yes := fs.Bool("yes", false, "确认执行未登记 task 或 --cmd 覆盖")
	cmdOverride := fs.String("cmd", "", "覆盖 entrypoint 命令（需 --yes）")
	positionals, err := parseFlags(fs, left)
	if err != nil {
		return ExitNotFound
	}
	if len(positionals) != 2 {
		fmt.Fprintln(a.Stderr, "用法: lg run <id> <task> [--yes] [--cmd CMD] [-- args...]")
		return ExitNotFound
	}
	id, task := positionals[0], positionals[1]
	entry, m, code := a.findMeta(id)
	if code != ExitOK {
		return code
	}
	ep, registered := m.Entrypoints[task]
	command := ep.Cmd
	if *cmdOverride != "" {
		command = *cmdOverride
	}
	switch {
	case *cmdOverride != "" && !*yes:
		fmt.Fprintln(a.Stderr, "--cmd 覆盖需要 --yes")
		return ExitInvalid
	case !registered && command == "":
		fmt.Fprintf(a.Stderr, "task %q 未登记，且未提供 --cmd\n", task)
		return ExitNotFound
	case !registered && !*yes:
		fmt.Fprintf(a.Stderr, "task %q 未登记，需加 --yes\n", task)
		return ExitInvalid
	}

	res, err := run.Execute(context.Background(), run.Options{
		Workspace: a.workspacePath(),
		ReqID:     m.ID,
		ReqDir:    entry.Dir,
		Task:      task,
		Docs:      docPaths(entry.Dir, m.Docs),
		Command:   command,
		Args:      taskArgs,
		Stdout:    a.Stdout,
		Stderr:    a.Stderr,
		ExtraEnv:  a.runEnv(),
	})
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}
	fmt.Fprintf(a.Stdout, "run %s\n  task     %s\n  status   %s（exit %d，%.1fs）\n  manifest %s\n",
		res.RunID, task, res.Manifest.Status, res.Manifest.ExitCode, res.Manifest.DurationS, res.ManifestPath)
	if res.Manifest.Status == contract.RunSuccess || res.Manifest.Status == contract.RunPartial {
		return ExitOK
	}
	return ExitRuntime
}

// docPaths 把 meta 里的相对文档路径展开为绝对路径（注入 WS_DOCS）。
func docPaths(reqDir string, docs []contract.Doc) []string {
	out := make([]string, 0, len(docs))
	for _, d := range docs {
		if d.Local != "" {
			out = append(out, filepath.Join(reqDir, d.Local))
		}
	}
	return out
}
