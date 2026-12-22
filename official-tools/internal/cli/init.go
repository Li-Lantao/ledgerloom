package cli

import (
	"flag"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
)

// initDirs 是工作区的标准骨架（与 规范/目录与命名约定.md 一致）。
var initDirs = []string{
	"projects",
	"规范",
	filepath.Join("知识库", "手册"),
	filepath.Join("知识库", "记录"),
	filepath.Join("知识库", "样例"),
	"config",
	"docs",
	"_审计",
	filepath.Join("分类"),
}

const workspaceReadme = `# LedgerLoom 工作区（数据目录）

> 这里是**数据**，不是源码仓。代码在 LedgerLoom 源码仓（` + "`py/ledgerloom_runtime`、`cmd/lg`" + `）。

## 目录

| 目录 | 放什么 |
|---|---|
| ` + "`projects/`" + ` | 项目/工作项（按时间批次分桶，类型由 Project Profile 定义） |
| ` + "`规范/`" + ` | 必须遵守的流程规范 |
| ` + "`知识库/手册/`" + ` | 说明书 / 工作流（现行，就地更新） |
| ` + "`知识库/记录/`" + ` | 事实记录（带日期，写完不改） |
| ` + "`config/`" + ` | 外部配置覆盖层（project-types / page profile / 限流） |
| ` + "`docs/`" + ` | 工作区级待办与说明 |
| ` + "`_审计/`" + ` | 带日期的一次性评估与审计 |

## 常用

` + "```bash\n" + `lg project types                    # 查看可用 Project Type Profiles 与默认类型
lg project add --title <项目名> --batch 2026-12 [--type generic|qa-test|product-design|software-development]
lg project list
lg project show <id> --context      # 开工上下文：目录 / 文档绝对路径 / 规范 / 入口
lg run <id> <task> -- …             # 受管执行，证据落 <项目>/var/runs/
ledgerloom_runtime help                        # 执行面能力清单
` + "```\n" + `
索引 ` + "`INDEX.md`" + ` / ` + "`requirements.json`" + ` 由 ` + "`lg project sync`" + ` 生成，勿手改。
`

const workspaceGitignore = `.DS_Store
.ledgerloom/
projects/*/*/var/
dist/
`

type initStep struct {
	rel    string
	isDir  bool
	action string
}

// cmdInit 建工作区骨架（幂等：已存在的保留不动）。
func (a *App) cmdInit(args []string) int {
	fs := flag.NewFlagSet("init", flag.ContinueOnError)
	fs.SetOutput(a.Stderr)
	path := fs.String("path", "", "工作区路径（默认 $LEDGERLOOM_WORKSPACE 或 ~/LedgerLoom）")
	asJSON := fs.Bool("json", false, "输出 JSON")
	withGit := fs.Bool("git", false, "顺带在工作区初始化 git 仓库（已是仓库则跳过）")
	noSeed := fs.Bool("no-seed", false, "不复制随包分发的「规范」种子")
	if _, err := parseFlags(fs, args); err != nil {
		return ExitNotFound
	}
	ws := a.workspacePath()
	if *path != "" {
		ws = *path
	}
	if ws == "" {
		fmt.Fprintln(a.Stderr, "无法确定工作区：HOME 未设置且未指定 --path/LEDGERLOOM_WORKSPACE。")
		fmt.Fprintln(a.Stderr, "  → lg init --path <目录>，或 export LEDGERLOOM_WORKSPACE=<目录> 后重试。")
		return ExitRuntime
	}
	ws, err := filepath.Abs(ws)
	if err != nil {
		fmt.Fprintln(a.Stderr, err)
		return ExitRuntime
	}

	var steps []initStep
	for _, rel := range initDirs {
		p := filepath.Join(ws, rel)
		action := "kept"
		if _, err := os.Stat(p); err != nil {
			if err := os.MkdirAll(p, 0o755); err != nil {
				fmt.Fprintf(a.Stderr, "建目录失败 %s: %v\n", rel, err)
				return ExitRuntime
			}
			action = "created"
			// git 不跟踪空目录：占位文件让 `lg init --git` 的骨架能进仓库
			if err := os.WriteFile(filepath.Join(p, ".gitkeep"), nil, 0o644); err != nil {
				fmt.Fprintf(a.Stderr, "写占位文件失败 %s/.gitkeep: %v\n", rel, err)
				return ExitRuntime
			}
		}
		steps = append(steps, initStep{rel: rel, isDir: true, action: action})
	}
	for _, f := range []struct{ rel, body string }{
		{"README.md", workspaceReadme},
		{".gitignore", workspaceGitignore},
	} {
		p := filepath.Join(ws, f.rel)
		action := "kept"
		if _, err := os.Stat(p); err != nil {
			if err := os.WriteFile(p, []byte(f.body), 0o644); err != nil {
				fmt.Fprintf(a.Stderr, "写文件失败 %s: %v\n", f.rel, err)
				return ExitRuntime
			}
			action = "created"
		}
		steps = append(steps, initStep{rel: f.rel, action: action})
	}

	// 规范种子：随包分发（<安装目录>/seed/规范）；只补缺，不覆盖工作区已有规范。
	seeded := []string{}
	var seedSrc string
	if !*noSeed {
		seedSrc = seedDir()
		copied, err := seedNorms(ws, seedSrc)
		if err != nil {
			fmt.Fprintf(a.Stderr, "⚠️  规范种子复制失败: %v\n", err)
		}
		seeded = copied
	}

	gitState := ""
	if *withGit {
		gitState = initGit(ws)
	}

	created := 0
	for _, s := range steps {
		if s.action == "created" {
			created++
		}
	}
	if *asJSON {
		return a.writeJSON(map[string]any{"workspace": ws, "created": created,
			"steps": steps, "git": gitState, "seed_dir": seedSrc, "seeded": seeded})
	}
	if created == 0 {
		fmt.Fprintf(a.Stdout, "工作区已就绪：%s（未改动）\n", ws)
	} else {
		fmt.Fprintf(a.Stdout, "已初始化工作区：%s（新建 %d 项，其余保留）\n", ws, created)
	}
	for _, s := range steps {
		if s.action == "created" {
			fmt.Fprintf(a.Stdout, "  + %s\n", s.rel)
		}
	}
	if len(seeded) > 0 {
		fmt.Fprintf(a.Stdout, "  规范种子: 复制 %d 篇到 规范/（已存在的保留）\n", len(seeded))
	} else if !*noSeed && seedSrc == "" {
		fmt.Fprintln(a.Stdout, "  规范种子: 未随包找到（可用 LG_SEED_DIR 指定）")
	}
	if gitState != "" {
		fmt.Fprintf(a.Stdout, "  git: %s\n", gitState)
	}
	// 非默认位置时，后续命令不会自动跟随 --path：必须显式指定，否则会落到 ~/LedgerLoom。
	if home, err := os.UserHomeDir(); err == nil && home != "" {
		if def := filepath.Join(home, "LedgerLoom"); ws != def {
			fmt.Fprintf(a.Stdout, "\n⚠️  该工作区不是默认位置 %s。后续命令请先：\n  export LEDGERLOOM_WORKSPACE=%s\n", def, ws)
		}
	}
	fmt.Fprintf(a.Stdout, "\n下一步：\n  lg project add --title <需求名> --batch %s\n", "2026-12")
	return ExitOK
}

// initGit 在工作区初始化 git 仓库（已存在则跳过）；不自动提交，避免脏写用户历史。
func initGit(dir string) string {
	if _, err := os.Stat(filepath.Join(dir, ".git")); err == nil {
		return "已存在仓库，跳过"
	}
	cmd := exec.Command("git", "init", "-q", dir)
	if out, err := cmd.CombinedOutput(); err != nil {
		return "初始化失败: " + strings.TrimSpace(string(out)) + " " + err.Error()
	}
	// 尝试一次初始提交（无 git 身份时静默跳过）
	add := exec.Command("git", "-C", dir, "add", "-A")
	_ = add.Run()
	commit := exec.Command("git", "-C", dir, "commit", "-q", "-m", "chore: 初始化 LedgerLoom 工作区")
	if err := commit.Run(); err != nil {
		return "已初始化仓库（未提交：缺 git 身份或无需提交）"
	}
	return "已初始化仓库并提交首个快照"
}
