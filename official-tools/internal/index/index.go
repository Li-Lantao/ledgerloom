// Package index 由各需求目录的 meta.json 重建派生索引，并导出入库快照
// （requirements.json + INDEX.md）。定位见 docs/design/storage.md：meta 是唯一真源，
// 本包产物全部可重建、勿手改。
package index

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"

	"ledgerloom-official-tools/internal/contract"
	"ledgerloom-official-tools/internal/db"
	"ledgerloom-official-tools/internal/registry"
)

// MetaHash 返回 meta.json 内容哈希（sha256 前 16 位），用于检测「改了没 sync」。
func MetaHash(data []byte) string {
	sum := sha256.Sum256(data)
	return hex.EncodeToString(sum[:])[:16]
}

// Build 扫描部署目录下的全部 meta.json，生成索引快照。
// 返回的快照只含需求/关联/文档（cases/runs/reports 由后续 scan 补充）。
// skipped 列出无效 meta（调用方决定是否中止）。
func Build(workspace string) (snap db.Snapshot, skipped []error, err error) {
	store := registry.New(workspace)
	entries, err := store.Scan()
	if err != nil {
		return db.Snapshot{}, nil, err
	}
	for _, e := range entries {
		if !e.HasMeta() {
			continue
		}
		data, readErr := os.ReadFile(e.MetaPath)
		if readErr != nil {
			skipped = append(skipped, fmt.Errorf("%s: %w", e.MetaPath, readErr))
			continue
		}
		m, loadErr := e.Load()
		if loadErr != nil {
			skipped = append(skipped, loadErr)
			continue
		}
		rel, relErr := filepath.Rel(workspace, e.Dir)
		if relErr != nil {
			rel = e.Dir
		}
		rel = filepath.ToSlash(rel)

		updated := ""
		if fi, statErr := os.Stat(e.MetaPath); statErr == nil {
			updated = fi.ModTime().Format(time.RFC3339)
		}
		snap.Requirements = append(snap.Requirements, db.Requirement{
			ID:        m.ID,
			Title:     m.Title,
			Batch:     m.Batch,
			Status:    string(m.Status),
			Owner:     m.Owner,
			Priority:  m.Priority,
			Domain:    m.Domain,
			Path:      rel,
			MetaPath:  registry.MetaName,
			MetaHash:  MetaHash(data),
			UpdatedAt: updated,
		})
		for kind, values := range impactPairs(m.Impact) {
			for _, v := range values {
				snap.Assoc = append(snap.Assoc, db.Assoc{ReqID: m.ID, Kind: kind, Value: v})
			}
		}
		for _, d := range m.Docs {
			snap.Docs = append(snap.Docs, db.Doc{
				ReqID:      m.ID,
				Title:      d.Title,
				Kind:       string(d.Kind),
				URL:        d.URL,
				Local:      d.Local,
				Caption:    d.Caption,
				ExportedAt: d.ExportedAt,
			})
		}
	}
	sort.Slice(snap.Requirements, func(i, j int) bool {
		if snap.Requirements[i].Batch != snap.Requirements[j].Batch {
			return snap.Requirements[i].Batch < snap.Requirements[j].Batch
		}
		return snap.Requirements[i].Title < snap.Requirements[j].Title
	})
	sort.Slice(snap.Assoc, func(i, j int) bool {
		if snap.Assoc[i].ReqID != snap.Assoc[j].ReqID {
			return snap.Assoc[i].ReqID < snap.Assoc[j].ReqID
		}
		if snap.Assoc[i].Kind != snap.Assoc[j].Kind {
			return snap.Assoc[i].Kind < snap.Assoc[j].Kind
		}
		return snap.Assoc[i].Value < snap.Assoc[j].Value
	})
	sort.Slice(snap.Docs, func(i, j int) bool {
		if snap.Docs[i].ReqID != snap.Docs[j].ReqID {
			return snap.Docs[i].ReqID < snap.Docs[j].ReqID
		}
		return snap.Docs[i].Title < snap.Docs[j].Title
	})
	return snap, skipped, nil
}

func impactPairs(im *contract.Impact) map[string][]string {
	if im == nil {
		return nil
	}
	return im.Values()
}

// RequirementsFile 是 requirements.json 的结构（导出快照，勿手改）。
type RequirementsFile struct {
	Version      int                 `json:"version"`
	GeneratedAt  string              `json:"generated_at"`
	Count        int                 `json:"count"`
	Requirements []RequirementExport `json:"requirements"`
}

// RequirementExport 是快照里的单条需求（固定字段投影）。
type RequirementExport struct {
	ID       string   `json:"id"`
	Title    string   `json:"title"`
	Batch    string   `json:"batch"`
	Status   string   `json:"status"`
	Owner    string   `json:"owner,omitempty"`
	Priority string   `json:"priority,omitempty"`
	Domain   []string `json:"domain,omitempty"`
	Path     string   `json:"path"`
	MetaHash string   `json:"meta_hash"`
}

// BuildRequirementsFile 把快照投影成 requirements.json 结构。
func BuildRequirementsFile(snap db.Snapshot, now time.Time) RequirementsFile {
	file := RequirementsFile{Version: 1, GeneratedAt: now.Format(time.RFC3339)}
	for _, r := range snap.Requirements {
		file.Requirements = append(file.Requirements, RequirementExport{
			ID: r.ID, Title: r.Title, Batch: r.Batch, Status: r.Status,
			Owner: r.Owner, Priority: r.Priority, Domain: r.Domain,
			Path: r.Path, MetaHash: r.MetaHash,
		})
	}
	file.Count = len(file.Requirements)
	if file.Requirements == nil {
		file.Requirements = []RequirementExport{}
	}
	return file
}

// RequirementsJSON 生成 requirements.json 的内容（2 空格缩进 + 末尾换行）。
func RequirementsJSON(snap db.Snapshot, now time.Time) ([]byte, error) {
	data, err := json.MarshalIndent(BuildRequirementsFile(snap, now), "", "  ")
	if err != nil {
		return nil, err
	}
	return append(data, '\n'), nil
}

// RenderMarkdown 生成 INDEX.md 内容。
func RenderMarkdown(snap db.Snapshot, now time.Time) []byte {
	return []byte(renderINDEX(snap, now))
}

// WriteFile 原子写文件（同目录临时文件 + rename）。
func WriteFile(path string, data []byte) error {
	return writeAtomic(path, data)
}

// WriteExports 原子写出 requirements.json 与 INDEX.md，返回两个文件路径。
func WriteExports(workspace string, snap db.Snapshot, now time.Time) (jsonPath, mdPath string, err error) {
	jsonPath = filepath.Join(workspace, "requirements.json")
	mdPath = filepath.Join(workspace, "INDEX.md")
	data, err := RequirementsJSON(snap, now)
	if err != nil {
		return "", "", err
	}
	if err := writeAtomic(jsonPath, data); err != nil {
		return "", "", err
	}
	if err := writeAtomic(mdPath, RenderMarkdown(snap, now)); err != nil {
		return "", "", err
	}
	return jsonPath, mdPath, nil
}

func renderINDEX(snap db.Snapshot, now time.Time) string {
	var b strings.Builder
	fmt.Fprintf(&b, "# 需求索引（生成物）\n\n")
	fmt.Fprintf(&b, "> 由 `lg project sync` 生成，**勿手改**；共 %d 条，%s。\n", len(snap.Requirements), now.Format("2006-01-02 15:04"))
	fmt.Fprintf(&b, "> 数据源：各需求目录 `meta.json`；导出快照见 [requirements.json](requirements.json)。\n\n")
	b.WriteString("| 需求 | ID | 批次 | 状态 | 负责人 | 领域 | 路径 |\n")
	b.WriteString("|---|---|---|---|---|---|---|\n")
	for _, r := range snap.Requirements {
		link := r.Path + "/"
		domain := "-"
		if len(r.Domain) > 0 {
			domain = strings.Join(r.Domain, "/")
		}
		owner := r.Owner
		if owner == "" {
			owner = "-"
		}
		fmt.Fprintf(&b, "| [%s](%s) | `%s` | %s | %s | %s | %s | %s |\n",
			r.Title, link, r.ID, r.Batch, r.Status, owner, domain, r.Path)
	}
	return b.String()
}

func writeAtomic(path string, data []byte) error {
	dir := filepath.Dir(path)
	tmp, err := os.CreateTemp(dir, ".tmp-*")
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
