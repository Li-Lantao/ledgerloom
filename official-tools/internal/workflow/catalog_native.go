package workflow

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"sync"
)

// NativeCatalog is the Go Executor's Tool Registry view. It aggregates the
// language-neutral core tool contract plus installed/trusted extension.json
// metadata without starting Python or importing extension code.
type NativeCatalog struct {
	ProviderDir string
	VersionRoot string
	once        sync.Once
	items       map[string]*CatalogInfo
	err         error
}

type nativeManifest struct {
	ID           string `json:"id"`
	Version      string `json:"version"`
	Runtime      string `json:"runtime"`
	CatalogGroup string `json:"catalog_group"`
	Families     map[string]struct {
		Commands []struct {
			Name    string `json:"name"`
			Risk    string `json:"risk"`
			Summary string `json:"summary"`
		} `json:"commands"`
	} `json:"families"`
}

func NewNativeCatalog(providerDir, versionRoot string) *NativeCatalog {
	return &NativeCatalog{ProviderDir: providerDir, VersionRoot: versionRoot}
}

func (c *NativeCatalog) loadManifest(id, path, group, origin string) (map[string]*CatalogInfo, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var m nativeManifest
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, fmt.Errorf("解析工具契约 %s: %w", path, err)
	}
	if id == "" {
		id = m.ID
	}
	out := map[string]*CatalogInfo{}
	fams := make([]string, 0, len(m.Families))
	for fam := range m.Families {
		fams = append(fams, fam)
	}
	sort.Strings(fams)
	for _, fam := range fams {
		for _, cmd := range m.Families[fam].Commands {
			if cmd.Name == "" {
				continue
			}
			specID := "spec/" + group + "/" + cmd.Name
			sub := ""
			if strings.HasPrefix(cmd.Name, fam+".") {
				sub = strings.TrimPrefix(cmd.Name, fam+".")
			}
			out[specID] = &CatalogInfo{ID: specID, Kind: "command", Category: "spec", Risk: cmd.Risk, Family: fam, Subcommand: sub, SpecVersion: "1"}
		}
	}
	_ = origin
	return out, nil
}

func (c *NativeCatalog) load() error {
	if c == nil || c.ProviderDir == "" {
		return &CatalogUnavailableError{Err: errors.New("Go Tool Catalog 未配置 core 工具契约目录")}
	}
	items := map[string]*CatalogInfo{}
	root := filepath.Dir(filepath.Dir(c.ProviderDir))
	// Core built-in tool contract is language-neutral configuration shipped next to the Executor.
	contract := filepath.Join(root, "config", "tool-catalog.json")
	if _, err := os.Stat(contract); err != nil {
		contract = filepath.Join(c.ProviderDir, "config", "extension.json")
	}
	items, err := c.loadManifest("ledgerloom-official-tools", contract, "ledgerloom-official-tools", "builtin")
	if err != nil {
		return &CatalogUnavailableError{Err: err}
	}
	// Installed/trusted MCP extensions: read manifest only, never execute code.
	if c.VersionRoot != "" {
		trusted := extensionTrustedIDs(c.VersionRoot)
		site := filepath.Join(c.VersionRoot, "extensions-site")
		entries, _ := os.ReadDir(site)
		for _, e := range entries {
			if !e.IsDir() {
				continue
			}
			path := filepath.Join(site, e.Name(), "extension.json")
			raw, err := os.ReadFile(path)
			if err != nil {
				continue
			}
			var m nativeManifest
			if json.Unmarshal(raw, &m) != nil || m.ID == "" || m.Runtime != "mcp" {
				continue
			}
			if !trusted[m.ID] {
				continue
			}
			group := m.ID
			if m.CatalogGroup != "" {
				group = m.CatalogGroup
			}
			ext, err := c.loadManifest(m.ID, path, group, "extension")
			if err != nil {
				return &CatalogUnavailableError{Err: err}
			}
			for k, v := range ext {
				items[k] = v
			}
		}
	}
	c.items = items
	return nil
}

func (c *NativeCatalog) List() (map[string]*CatalogInfo, error) {
	if c == nil {
		return nil, &CatalogUnavailableError{Err: errors.New("native catalog is nil")}
	}
	c.once.Do(func() {
		if err := c.load(); err != nil {
			c.err = err
		}
	})
	if c.err != nil {
		return nil, c.err
	}
	return c.items, nil
}

func (c *NativeCatalog) Show(id string) (*CatalogInfo, error) {
	items, err := c.List()
	if err != nil {
		return nil, err
	}
	if it := items[id]; it != nil {
		return it, nil
	}
	return nil, ErrCatalogNotFound
}
