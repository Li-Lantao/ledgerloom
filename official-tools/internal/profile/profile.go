// Package profile loads external Project Type Profiles.
// The binary knows only this generic schema; project-type names, directories,
// optional project-local directories, README templates and recommended workflows
// are configuration data.
package profile

import (
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
)

const SchemaVersion = 1

var reID = regexp.MustCompile(`^[a-z][a-z0-9-]*$`)

// Profile describes one external project type.
type Profile struct {
	SchemaVersion       int      `json:"schema_version"`
	ID                  string   `json:"id"`
	Name                string   `json:"name"`
	Description         string   `json:"description,omitempty"`
	Directories         []string `json:"directories,omitempty"`
	OptionalDirectories []string `json:"optional_directories,omitempty"`
	DefaultWorkflows    []string `json:"default_workflows,omitempty"`
	ReadmeTemplate      string   `json:"readme_template"`
	SourcePath          string   `json:"-"`
}

// Defaults is optional workspace configuration for new/legacy projects without explicit type.
type Defaults struct {
	DefaultType string `json:"default_type"`
	LegacyType  string `json:"legacy_default"`
	SourcePath  string `json:"-"`
}

// Roots returns profile search roots from highest to lowest precedence.
func Roots(workspace string) []string {
	var roots []string
	if raw := strings.TrimSpace(os.Getenv("LEDGERLOOM_PROJECT_TYPES_DIR")); raw != "" {
		for _, entry := range filepath.SplitList(raw) {
			if entry = strings.TrimSpace(entry); entry != "" {
				roots = append(roots, entry)
			}
		}
	}
	if workspace != "" {
		roots = append(roots, filepath.Join(workspace, "config", "project-types"))
	}
	if exe, err := os.Executable(); err == nil {
		if resolved, err := filepath.EvalSymlinks(exe); err == nil {
			exe = resolved
		}
		roots = append(roots, filepath.Join(filepath.Dir(exe), "config", "project-types"))
	}
	if cwd, err := os.Getwd(); err == nil {
		dir := cwd
		for i := 0; i < 6; i++ {
			roots = append(roots, filepath.Join(dir, "config", "project-types"))
			parent := filepath.Dir(dir)
			if parent == dir {
				break
			}
			dir = parent
		}
	}
	seen := map[string]bool{}
	var out []string
	for _, r := range roots {
		r = filepath.Clean(r)
		if !seen[r] {
			seen[r] = true
			out = append(out, r)
		}
	}
	return out
}

func validate(p *Profile, path string) error {
	if p.SchemaVersion != SchemaVersion {
		return fmt.Errorf("%s: schema_version 必须为 %d", path, SchemaVersion)
	}
	if !reID.MatchString(p.ID) {
		return fmt.Errorf("%s: 非法 profile id %q", path, p.ID)
	}
	if strings.TrimSpace(p.Name) == "" {
		return fmt.Errorf("%s: 缺少 name", path)
	}
	if strings.TrimSpace(p.ReadmeTemplate) == "" {
		return fmt.Errorf("%s: 缺少 readme_template", path)
	}
	for _, d := range append(append([]string{}, p.Directories...), p.OptionalDirectories...) {
		clean := filepath.Clean(d)
		if d == "" || filepath.IsAbs(d) || clean == ".." || strings.HasPrefix(clean, ".."+string(os.PathSeparator)) {
			return fmt.Errorf("%s: 非法目录 %q（必须为项目内相对路径）", path, d)
		}
	}
	for _, w := range p.DefaultWorkflows {
		if !strings.Contains(w, ".") || strings.HasPrefix(w, ".") {
			return fmt.Errorf("%s: default_workflows 含非法 workflow 引用 %q", path, w)
		}
	}
	return nil
}

// Load returns profiles keyed by id; higher-precedence roots override lower ones.
func Load(workspace string) (map[string]Profile, error) {
	out := map[string]Profile{}
	roots := Roots(workspace)
	for i := len(roots) - 1; i >= 0; i-- {
		root := roots[i]
		entries, err := os.ReadDir(root)
		if err != nil {
			if os.IsNotExist(err) {
				continue
			}
			return nil, err
		}
		for _, e := range entries {
			if e.IsDir() || filepath.Ext(e.Name()) != ".json" {
				continue
			}
			path := filepath.Join(root, e.Name())
			raw, err := os.ReadFile(path)
			if err != nil {
				return nil, err
			}
			var p Profile
			if err := json.Unmarshal(raw, &p); err != nil {
				return nil, fmt.Errorf("%s: %w", path, err)
			}
			if err := validate(&p, path); err != nil {
				return nil, err
			}
			p.SourcePath = path
			out[p.ID] = p
		}
	}
	return out, nil
}

// Get resolves one profile id.
func Get(workspace, id string) (Profile, error) {
	all, err := Load(workspace)
	if err != nil {
		return Profile{}, err
	}
	p, ok := all[id]
	if !ok {
		ids := make([]string, 0, len(all))
		for k := range all {
			ids = append(ids, k)
		}
		sort.Strings(ids)
		return Profile{}, fmt.Errorf("未知项目类型 %q；可用类型: %s", id, strings.Join(ids, ", "))
	}
	return p, nil
}

// List returns all profiles sorted by id.
func List(workspace string) ([]Profile, error) {
	all, err := Load(workspace)
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0, len(all))
	for id := range all {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	out := make([]Profile, 0, len(ids))
	for _, id := range ids {
		out = append(out, all[id])
	}
	return out, nil
}

// ReadDefaults returns workspace project defaults; missing file yields generic defaults.
func ReadDefaults(workspace string) Defaults {
	d := Defaults{DefaultType: "generic", LegacyType: "generic"}
	if env := strings.TrimSpace(os.Getenv("LEDGERLOOM_DEFAULT_PROJECT_TYPE")); env != "" {
		d.DefaultType = env
	}
	path := filepath.Join(workspace, "config", "project-defaults.json")
	if raw, err := os.ReadFile(path); err == nil {
		var cfg struct {
			DefaultType string `json:"default_type"`
			LegacyType  string `json:"legacy_default"`
		}
		if json.Unmarshal(raw, &cfg) == nil {
			if strings.TrimSpace(cfg.DefaultType) != "" {
				d.DefaultType = cfg.DefaultType
			}
			if strings.TrimSpace(cfg.LegacyType) != "" {
				d.LegacyType = cfg.LegacyType
			}
			d.SourcePath = path
		}
	}
	if d.LegacyType == "" {
		d.LegacyType = d.DefaultType
	}
	return d
}

// EffectiveType returns the stored type or the workspace legacy default for old projects.
func EffectiveType(workspace, stored string) string {
	if strings.TrimSpace(stored) != "" {
		return stored
	}
	return ReadDefaults(workspace).LegacyType
}

// Render replaces simple {{key}} placeholders without executing templates.
func Render(text string, vars map[string]string) string {
	for k, v := range vars {
		text = strings.ReplaceAll(text, "{{"+k+"}}", v)
	}
	return text
}
