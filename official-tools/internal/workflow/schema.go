package workflow

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"sync"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"golang.org/x/text/language"
	"golang.org/x/text/message"
)

// workflowSchemaJSON 是 schemas/workflow.schema.json 的构建内副本；
// TestEmbeddedSchemaMatchesCanonical 保证两者字节一致。
//
//go:embed workflow.schema.json
var workflowSchemaJSON []byte

var (
	schemaOnce sync.Once
	schemaInst *jsonschema.Schema
	schemaErr  error
)

func compiledWorkflowSchema() (*jsonschema.Schema, error) {
	schemaOnce.Do(func() {
		var doc any
		if err := json.Unmarshal(workflowSchemaJSON, &doc); err != nil {
			schemaErr = fmt.Errorf("解析内嵌 workflow schema: %w", err)
			return
		}
		c := jsonschema.NewCompiler()
		const url = "https://ledgerloom.local/schemas/workflow.schema.json"
		if err := c.AddResource(url, doc); err != nil {
			schemaErr = fmt.Errorf("加载内嵌 workflow schema: %w", err)
			return
		}
		schemaInst, schemaErr = c.Compile(url)
	})
	return schemaInst, schemaErr
}

// validateSchema 用 JSON Schema 校验原始 workflow.json 字节，返回结构化问题。
func validateSchema(data []byte) []Issue {
	schema, err := compiledWorkflowSchema()
	if err != nil {
		return []Issue{{Code: "schema_unavailable", Field: "workflow.json", Message: err.Error()}}
	}
	var doc any
	if err := json.Unmarshal(data, &doc); err != nil {
		return []Issue{{Code: "invalid_json", Field: "workflow.json", Message: "不是有效 JSON: " + err.Error()}}
	}
	if err := schema.Validate(doc); err != nil {
		if ve, ok := err.(*jsonschema.ValidationError); ok {
			return schemaIssues(ve)
		}
		return []Issue{{Code: "schema_invalid", Field: "workflow.json", Message: err.Error()}}
	}
	return nil
}

func schemaIssues(ve *jsonschema.ValidationError) []Issue {
	var out []Issue
	var walk func(e *jsonschema.ValidationError)
	walk = func(e *jsonschema.ValidationError) {
		if len(e.Causes) == 0 {
			field := "workflow.json"
			if len(e.InstanceLocation) > 0 {
				field = ""
				for i, seg := range e.InstanceLocation {
					if i > 0 {
						field += "."
					}
					field += seg
				}
			}
			msg := e.ErrorKind.LocalizedString(message.NewPrinter(language.English))
			if msg == "" {
				msg = e.ErrorKind.KeywordPath()[0]
			}
			out = append(out, Issue{Code: "schema_invalid", Field: field, Message: msg})
			return
		}
		for _, c := range e.Causes {
			walk(c)
		}
	}
	walk(ve)
	if len(out) == 0 {
		out = append(out, Issue{Code: "schema_invalid", Field: "workflow.json", Message: ve.Error()})
	}
	return out
}
