package mcpclient

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

type contractManifest struct {
	ID         string `json:"id"`
	Version    string `json:"version"`
	Runtime    string `json:"runtime"`
	Entrypoint struct {
		Transport string   `json:"transport"`
		Command   []string `json:"command"`
	} `json:"entrypoint"`
	Families map[string]struct {
		Commands []struct {
			Name        string `json:"name"`
			MCPTool     string `json:"mcp_tool"`
			Risk        string `json:"risk"`
			InputSchema struct {
				Type       string         `json:"type"`
				Properties map[string]any `json:"properties"`
			} `json:"input_schema"`
		} `json:"commands"`
	} `json:"families"`
}

func TestDomainExtensionContracts(t *testing.T) {
	root, _ := filepath.Abs(filepath.Join("..", ".."))
	want := map[string]int{"ledgerloom-http": 3, "ledgerloom-doc": 3, "ledgerloom-mysql-test": 1, "ledgerloom-page": 32, "ledgerloom-runtime-tools": 17}
	wantVersion := map[string]string{"ledgerloom-page": "0.1.1", "ledgerloom-runtime-tools": "0.1.1"}
	for id, count := range want {
		mp, err := FindManifest(root, id)
		if err != nil {
			t.Fatalf("%s: %v", id, err)
		}
		raw, _ := os.ReadFile(mp)
		var m contractManifest
		if err := json.Unmarshal(raw, &m); err != nil {
			t.Fatalf("%s manifest: %v", id, err)
		}
		version := "0.1.1"
		if v, ok := wantVersion[id]; ok {
			version = v
		}
		if m.ID != id || m.Version != version || m.Runtime != "mcp" || m.Entrypoint.Transport != "stdio" || len(m.Entrypoint.Command) < 2 {
			t.Fatalf("%s invalid identity/runtime/stdio", id)
		}
		seenTool, seenName, total := map[string]bool{}, map[string]bool{}, 0
		for fam, f := range m.Families {
			for _, c := range f.Commands {
				total++
				if c.Name == "" || c.MCPTool == "" || seenTool[c.MCPTool] || seenName[c.Name] {
					t.Fatalf("%s duplicate/empty tool %+v", id, c)
				}
				seenTool[c.MCPTool], seenName[c.Name] = true, true
				if c.InputSchema.Type != "object" {
					t.Fatalf("%s %s schema must be object", id, c.Name)
				}

				if c.Risk == "" {
					t.Fatalf("%s %s missing risk", id, c.Name)
				}
				if id == "ledgerloom-http" && c.Name == "http.post" && c.Risk != "write" {
					t.Fatalf("http.post risk=%s want write", c.Risk)
				}
				if id == "ledgerloom-page" && (c.Name == "page.read-table" || c.Name == "page.shot" || c.Name == "page.capture" || c.Name == "page.annotate") && c.Risk != "read" {
					t.Fatalf("%s risk=%s want read", c.Name, c.Risk)
				}
				_ = fam
			}
		}
		if total != count {
			t.Fatalf("%s tools=%d want %d", id, total, count)
		}
	}
}

func TestMCPArgMappingPositionalsAndArrays(t *testing.T) {
	schema := map[string]any{
		"topic_path": map[string]any{"type": "array", "x-positional": true},
		"search":     map[string]any{"type": "string", "x-flag": "--search"},
	}
	got, err := argsFromCLI([]string{"page", "--search", "adjust"}, schema)
	if err != nil {
		t.Fatal(err)
	}
	if got["search"] != "adjust" {
		t.Fatalf("search=%v", got["search"])
	}
	if arr, ok := got["topic_path"].([]any); !ok || len(arr) != 1 || arr[0] != "page" {
		t.Fatalf("topic_path=%v", got["topic_path"])
	}
}
