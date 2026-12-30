package workflow

import (
	_ "embed"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"strings"
	"sync"

	"github.com/santhosh-tekuri/jsonschema/v6"
	"golang.org/x/text/language"
	"golang.org/x/text/message"
)

//go:embed skill-decomposition-plan.schema.json
var decompositionSchemaJSON []byte

var (
	decompositionOnce sync.Once
	decompositionInst *jsonschema.Schema
	decompositionErr  error
)

// DecompositionIssue 是 decomposition-plan 校验失败的单项问题。
type DecompositionIssue struct {
	Code    string `json:"code"`
	Field   string `json:"field"`
	Message string `json:"message"`
}

// DecompositionCheckResult 是 workflow.check-decomposition 的结果。
type DecompositionCheckResult struct {
	OK           bool                 `json:"ok"`
	SourceSkill  string               `json:"source_skill,omitempty"`
	Capabilities int                  `json:"capabilities"`
	Tools        int                  `json:"tools"`
	Workflows    int                  `json:"workflows"`
	Issues       []DecompositionIssue `json:"issues,omitempty"`
}

type decompositionPlan struct {
	SourceSkill  string `json:"source_skill"`
	Capabilities []struct {
		CandidateID       string `json:"candidate_id"`
		Disposition       string `json:"disposition"`
		TargetExtensionID string `json:"target_extension_id"`
	} `json:"capabilities"`
	Composition []struct {
		WorkflowID string   `json:"workflow_id"`
		Steps      []string `json:"steps"`
	} `json:"composition"`
	Handoff struct {
		Extensions []struct {
			ID    string   `json:"id"`
			Tools []string `json:"tools"`
		} `json:"extensions"`
		Workflows []struct {
			ID string `json:"id"`
		} `json:"workflows"`
		NextWorkflows []string `json:"next_workflows"`
	} `json:"handoff"`
}

func compiledDecompositionSchema() (*jsonschema.Schema, error) {
	decompositionOnce.Do(func() {
		var doc any
		if err := json.Unmarshal(decompositionSchemaJSON, &doc); err != nil {
			decompositionErr = fmt.Errorf("解析内嵌 decomposition schema: %w", err)
			return
		}
		c := jsonschema.NewCompiler()
		const url = "https://ledgerloom.local/schemas/skill-decomposition-plan.schema.json"
		if err := c.AddResource(url, doc); err != nil {
			decompositionErr = fmt.Errorf("加载内嵌 decomposition schema: %w", err)
			return
		}
		decompositionInst, decompositionErr = c.Compile(url)
	})
	return decompositionInst, decompositionErr
}

// CheckDecompositionPlanFile 校验 decomposition-plan.json 文件（结构 + 交接一致性）。
func CheckDecompositionPlanFile(path string) (*DecompositionCheckResult, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("读取 decomposition-plan 失败: %w", err)
	}
	return ValidateDecompositionPlan(data), nil
}

// ValidateDecompositionPlan 用 JSON Schema 和语义规则校验 decomposition-plan。
func ValidateDecompositionPlan(data []byte) *DecompositionCheckResult {
	out := &DecompositionCheckResult{}
	add := func(code, field, msg string) {
		out.Issues = append(out.Issues, DecompositionIssue{Code: code, Field: field, Message: msg})
	}
	var doc any
	if err := json.Unmarshal(data, &doc); err != nil {
		add("invalid_json", "decomposition-plan.json", "不是有效 JSON: "+err.Error())
		out.OK = false
		return out
	}
	schema, err := compiledDecompositionSchema()
	if err != nil {
		add("schema_unavailable", "decomposition-plan.json", err.Error())
		out.OK = false
		return out
	}
	if err := schema.Validate(doc); err != nil {
		var ve *jsonschema.ValidationError
		if errors.As(err, &ve) {
			walkDecompositionSchemaErrors(ve, func(field, msg string) {
				add("schema_invalid", field, msg)
			})
		} else {
			add("schema_invalid", "decomposition-plan.json", err.Error())
		}
		out.OK = false
		return out
	}
	var plan decompositionPlan
	if err := json.Unmarshal(data, &plan); err != nil {
		add("invalid_json", "decomposition-plan.json", err.Error())
		out.OK = false
		return out
	}
	out.SourceSkill = plan.SourceSkill
	out.Capabilities = len(plan.Capabilities)

	capByID := map[string]struct {
		Disposition       string
		TargetExtensionID string
	}{}
	for i, c := range plan.Capabilities {
		field := fmt.Sprintf("capabilities.%d.candidate_id", i)
		if _, exists := capByID[c.CandidateID]; exists {
			add("duplicate_candidate_id", field, "candidate_id 重复: "+c.CandidateID)
		}
		capByID[c.CandidateID] = struct {
			Disposition       string
			TargetExtensionID string
		}{c.Disposition, c.TargetExtensionID}
	}

	compositionByID := map[string]bool{}
	for i, comp := range plan.Composition {
		field := fmt.Sprintf("composition.%d.workflow_id", i)
		if compositionByID[comp.WorkflowID] {
			add("duplicate_workflow_id", field, "composition.workflow_id 重复: "+comp.WorkflowID)
		}
		compositionByID[comp.WorkflowID] = true
		cap, ok := capByID[comp.WorkflowID]
		if !ok {
			add("composition_workflow_unknown", field, "composition.workflow_id 必须对应 disposition=workflow 的 candidate_id: "+comp.WorkflowID)
		} else if cap.Disposition != "workflow" {
			add("composition_workflow_disposition", field, "composition 引用的 candidate_id 必须 disposition=workflow: "+comp.WorkflowID)
		}
		for j, step := range comp.Steps {
			stepField := fmt.Sprintf("composition.%d.steps.%d", i, j)
			sc, ok := capByID[step]
			if !ok {
				add("composition_step_unknown", stepField, "steps 引用了不存在的 candidate_id: "+step)
				continue
			}
			if sc.Disposition == "deprecate" {
				add("composition_step_deprecated", stepField, "steps 不能引用 deprecate 能力: "+step)
			}
		}
	}

	toolOwner := map[string]string{}
	extensionIDs := map[string]bool{}
	for i, ext := range plan.Handoff.Extensions {
		field := fmt.Sprintf("handoff.extensions.%d.id", i)
		if extensionIDs[ext.ID] {
			add("duplicate_extension_id", field, "handoff.extensions id 重复: "+ext.ID)
		}
		extensionIDs[ext.ID] = true
		for j, tool := range ext.Tools {
			toolField := fmt.Sprintf("handoff.extensions.%d.tools.%d", i, j)
			cap, ok := capByID[tool]
			if !ok {
				add("handoff_tool_unknown", toolField, "交接工具未在 capabilities 中声明: "+tool)
				continue
			}
			if cap.Disposition != "mcp_tool" {
				add("handoff_tool_disposition", toolField, "交接工具必须 disposition=mcp_tool: "+tool)
			}
			if prev, dup := toolOwner[tool]; dup {
				add("duplicate_handoff_tool", toolField, fmt.Sprintf("工具 %s 同时出现在扩展 %s 与 %s", tool, prev, ext.ID))
			}
			toolOwner[tool] = ext.ID
			if cap.TargetExtensionID != "" && cap.TargetExtensionID != ext.ID {
				add("handoff_extension_mismatch", toolField, fmt.Sprintf("工具 %s 目标扩展 %s 与交接扩展 %s 不一致", tool, cap.TargetExtensionID, ext.ID))
			}
		}
	}

	handoffWorkflows := map[string]bool{}
	for i, wf := range plan.Handoff.Workflows {
		field := fmt.Sprintf("handoff.workflows.%d.id", i)
		if handoffWorkflows[wf.ID] {
			add("duplicate_handoff_workflow", field, "handoff.workflows id 重复: "+wf.ID)
		}
		handoffWorkflows[wf.ID] = true
		cap, ok := capByID[wf.ID]
		if !ok {
			add("handoff_workflow_unknown", field, "handoff.workflows 必须对应 capabilities 中的 workflow 能力: "+wf.ID)
			continue
		}
		if cap.Disposition != "workflow" {
			add("handoff_workflow_disposition", field, "handoff.workflows 对应能力必须 disposition=workflow: "+wf.ID)
		}
		if !compositionByID[wf.ID] {
			add("handoff_workflow_composition_missing", field, "handoff.workflows 缺少 composition 步骤定义: "+wf.ID)
		}
	}

	hasTool, hasWorkflow := false, false
	for id, c := range capByID {
		if c.Disposition == "mcp_tool" {
			hasTool = true
			if _, ok := toolOwner[id]; !ok {
				add("tool_handoff_missing", "handoff.extensions", "disposition=mcp_tool 的能力未进入 handoff.extensions: "+id)
			}
		}
		if c.Disposition == "workflow" {
			hasWorkflow = true
			if !handoffWorkflows[id] {
				add("workflow_handoff_missing", "handoff.workflows", "disposition=workflow 的能力未进入 handoff.workflows: "+id)
			}
		}
	}
	next := map[string]bool{}
	for _, n := range plan.Handoff.NextWorkflows {
		next[n] = true
	}
	if hasTool && !next["ledgerloom-governance.mcp-adoption"] {
		add("handoff_next_workflow_missing", "handoff.next_workflows", "存在 MCP 工具候选时必须交接 ledgerloom-governance.mcp-adoption")
	}
	if hasWorkflow && !next["ledgerloom-governance.workflow-authoring"] {
		add("handoff_next_workflow_missing", "handoff.next_workflows", "存在工作流候选时必须交接 ledgerloom-governance.workflow-authoring")
	}

	out.Tools = len(toolOwner)
	out.Workflows = len(handoffWorkflows)
	out.OK = len(out.Issues) == 0
	return out
}

func walkDecompositionSchemaErrors(ve *jsonschema.ValidationError, emit func(field, msg string)) {
	if len(ve.Causes) == 0 {
		field := "decomposition-plan.json"
		if len(ve.InstanceLocation) > 0 {
			field = strings.Join(ve.InstanceLocation, ".")
		}
		msg := ve.ErrorKind.LocalizedString(message.NewPrinter(language.English))
		if msg == "" {
			msg = ve.ErrorKind.KeywordPath()[0]
		}
		emit(field, msg)
		return
	}
	for _, c := range ve.Causes {
		walkDecompositionSchemaErrors(c, emit)
	}
}
