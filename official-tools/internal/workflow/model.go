// Package workflow 实现 LedgerLoom 工作流对象管理：加载、作用域解析、校验、
// 渲染、项目运行留痕。prompt 是工作流的最佳/默认形式；脚本只作为固定复用段 helper。
package workflow

import (
	"encoding/json"
	"fmt"
	"strings"
)

// SchemaVersion 是 workflow.json 的当前 schema 版本。
const SchemaVersion = 1

// Status 是工作流对象生命周期状态。
type Status string

const (
	StatusDraft      Status = "draft"
	StatusActive     Status = "active"
	StatusDeprecated Status = "deprecated"
)

// Statuses 按 schema enum 顺序列出全部状态。
var Statuses = []Status{StatusDraft, StatusActive, StatusDeprecated}

// Valid 报告状态是否合法。
func (s Status) Valid() bool {
	for _, v := range Statuses {
		if s == v {
			return true
		}
	}
	return false
}

// Scope 是工作流对象的作用域。
type Scope string

const (
	ScopeWorkspace Scope = "workspace"
	ScopePack      Scope = "pack"
	ScopeProject   Scope = "project"
)

func scopeRank(s Scope) int {
	switch s {
	case ScopeWorkspace:
		return 2
	case ScopeProject:
		return 3
	case ScopePack:
		return 0
	default:
		return 0
	}
}

// InputSpec 描述一个工作流输入。
type InputSpec struct {
	Type        string `json:"type"`
	Required    bool   `json:"required,omitempty"`
	Description string `json:"description,omitempty"`
	Default     any    `json:"default,omitempty"`
	Enum        []any  `json:"enum,omitempty"`
	Sensitive   bool   `json:"sensitive,omitempty"`
}

// OutputSpec 描述一个工作流输出（prompt 工作流为声明式契约）。
type OutputSpec struct {
	Type        string `json:"type"`
	Description string `json:"description,omitempty"`
}

// Binding 把工作流内能力角色绑定到工具或精准命令。
type Binding struct {
	Kind      string `json:"kind"` // command | tool | skill
	Ref       string `json:"ref"`
	Operation string `json:"operation,omitempty"`
	Version   string `json:"version,omitempty"`
}

// Dependency 声明工作流依赖的工具/声明。
type Dependency struct {
	Ref     string `json:"ref"`
	Version string `json:"version,omitempty"`
}

// Execution 描述工作流执行体：prompt 为主体，helpers 为可选具体实现。
type Execution struct {
	Prompt        string   `json:"prompt"`
	Helpers       []string `json:"helpers,omitempty"`
	References    []string `json:"references,omitempty"`
	Docs          []string `json:"docs,omitempty"`
	DocRefs       []string `json:"doc_refs,omitempty"`
	KnowledgeRefs []string `json:"knowledge_refs,omitempty"`
	SkillRefs     []string `json:"skill_refs,omitempty"`
}

// Limits 是工作流级限制/只读约定。
type Limits struct {
	ReadOnly bool `json:"read_only,omitempty"`
	MaxRuns  int  `json:"max_runs,omitempty"`
}

// Evidence 是工作流级证据约定。
type Evidence struct {
	Manifest  bool     `json:"manifest,omitempty"`
	Artifacts []string `json:"artifacts,omitempty"`
}

// Permissions 是工作流级工具权限声明（默认路径的约束，不是安全沙箱）。
type Permissions struct {
	AllowedTools  []string `json:"allowed_tools,omitempty"`
	DeniedTools   []string `json:"denied_tools,omitempty"`
	AllowTakeover *bool    `json:"allow_takeover,omitempty"`
}

// Provenance 记录工作流来源与审查信息；外部来源必须完整记录。
type Provenance struct {
	Origin             string            `json:"origin,omitempty"` // local | external | workflow-pack | workflow-pack-template
	PackID             string            `json:"pack_id,omitempty"`
	PackVersion        string            `json:"pack_version,omitempty"`
	SourceDigest       string            `json:"source_digest,omitempty"`
	ForkedFrom         string            `json:"forked_from,omitempty"`
	BaseVersion        string            `json:"base_version,omitempty"`
	BaseDigest         string            `json:"base_digest,omitempty"`
	BaseAssets         map[string]string `json:"base_assets,omitempty"`
	BaseWorkflowDigest string            `json:"base_workflow_digest,omitempty"`
	ForkedAt           string            `json:"forked_at,omitempty"`
	SourceType         string            `json:"source_type,omitempty"`
	SourceRef          string            `json:"source_ref,omitempty"`
	SourceVersion      string            `json:"source_version,omitempty"`
	Checksum           string            `json:"checksum,omitempty"`
	License            string            `json:"license,omitempty"`
	Trust              string            `json:"trust,omitempty"` // trusted | review-required
	ReviewedBy         string            `json:"reviewed_by,omitempty"`
	ReviewedAt         string            `json:"reviewed_at,omitempty"`
}

// Workflow 是工作流对象的元数据与绑定契约。
type Workflow struct {
	SchemaVersion        int                   `json:"schema_version"`
	ID                   string                `json:"id"`
	Name                 string                `json:"name"`
	Version              string                `json:"version"`
	Status               Status                `json:"status"`
	Owner                string                `json:"owner,omitempty"`
	Summary              string                `json:"summary"`
	WhenToUse            []string              `json:"when_to_use,omitempty"`
	NotFor               []string              `json:"not_for,omitempty"`
	Tags                 []string              `json:"tags,omitempty"`
	Inputs               map[string]InputSpec  `json:"inputs,omitempty"`
	Outputs              map[string]OutputSpec `json:"outputs,omitempty"`
	Bindings             map[string]Binding    `json:"bindings,omitempty"`
	Dependencies         []Dependency          `json:"dependencies,omitempty"`
	Execution            Execution             `json:"execution"`
	Limits               *Limits               `json:"limits,omitempty"`
	Evidence             *Evidence             `json:"evidence,omitempty"`
	Risk                 string                `json:"risk,omitempty"`
	Permissions          *Permissions          `json:"permissions,omitempty"`
	RequiresConfirmation bool                  `json:"requires_confirmation,omitempty"`
	OnFailure            string                `json:"on_failure,omitempty"`
	Evals                []string              `json:"evals,omitempty"`
	Provenance           *Provenance           `json:"provenance,omitempty"`
}

// Shadow 记录被更高作用域覆盖的同名工作流。
type Shadow struct {
	Scope Scope  `json:"scope"`
	Dir   string `json:"dir"`
}

// Resolved 是加载后的工作流对象及其位置。
type Resolved struct {
	Workflow     *Workflow
	Dir          string
	Scope        Scope
	MetaPath     string
	PromptPath   string
	Digest       string
	Shadowed     []Shadow
	Raw          []byte
	BundleDigest string
	AssetDigests map[string]string
	Release      *Release
	Labels       []string
	PackID       string
	PackVersion  string
	PackRoot     string
}

// CatalogEntry 是工作流目录给模型/用户语义选择用的摘要。
type CatalogEntry struct {
	ID           string                `json:"id"`
	Namespace    string                `json:"namespace"`
	Name         string                `json:"name"`
	Version      string                `json:"version"`
	Status       Status                `json:"status"`
	Scope        Scope                 `json:"scope"`
	Owner        string                `json:"owner,omitempty"`
	Summary      string                `json:"summary"`
	WhenToUse    []string              `json:"when_to_use,omitempty"`
	NotFor       []string              `json:"not_for,omitempty"`
	Tags         []string              `json:"tags,omitempty"`
	Inputs       map[string]InputSpec  `json:"inputs,omitempty"`
	Outputs      map[string]OutputSpec `json:"outputs,omitempty"`
	Shadowed     []Shadow              `json:"shadowed,omitempty"`
	BundleDigest string                `json:"bundle_digest,omitempty"`
	Labels       []string              `json:"labels,omitempty"`
	Released     bool                  `json:"released,omitempty"`
	PackID       string                `json:"pack_id,omitempty"`
	PackVersion  string                `json:"pack_version,omitempty"`
}

// Issue 是一条工作流校验问题。
type Issue struct {
	Code    string `json:"code,omitempty"`
	Field   string `json:"field,omitempty"`
	Message string `json:"message"`
}

// ValidationError 汇总校验问题。
type ValidationError struct {
	Issues []Issue
}

func (e *ValidationError) Error() string {
	if e == nil || len(e.Issues) == 0 {
		return "工作流校验失败"
	}
	parts := make([]string, 0, len(e.Issues))
	for _, it := range e.Issues {
		if it.Field != "" {
			parts = append(parts, it.Field+": "+it.Message)
		} else {
			parts = append(parts, it.Message)
		}
	}
	return "工作流校验失败: " + strings.Join(parts, "; ")
}

// HasCode 报告是否包含指定 code 的问题。
func (e *ValidationError) HasCode(code string) bool {
	if e == nil {
		return false
	}
	for _, it := range e.Issues {
		if it.Code == code {
			return true
		}
	}
	return false
}

// NotFoundError 表示工作流或项目未找到。
type NotFoundError struct {
	Kind string
	ID   string
}

func (e *NotFoundError) Error() string {
	if e.Kind == "" {
		e.Kind = "工作流"
	}
	return fmt.Sprintf("未找到%s: %s", e.Kind, e.ID)
}

// DuplicateError 表示同一作用域出现重复工作流 ID。
type DuplicateError struct {
	ID   string
	Dirs []string
}

func (e *DuplicateError) Error() string {
	return fmt.Sprintf("工作流 ID %q 在同一作用域重复: %s", e.ID, strings.Join(e.Dirs, ", "))
}

// ValidationResult 是单个工作流的校验结果。
type ValidationResult struct {
	ID      string  `json:"id"`
	Scope   Scope   `json:"scope,omitempty"`
	Release string  `json:"release,omitempty"`
	Dir     string  `json:"dir,omitempty"`
	OK      bool    `json:"ok"`
	Issues  []Issue `json:"issues,omitempty"`
}

// ResolvedBinding 是绑定解析后的确定性目标。
type ResolvedBinding struct {
	Kind      string `json:"kind"`
	Ref       string `json:"ref"`
	Operation string `json:"operation,omitempty"`
	Version   string `json:"version,omitempty"`
	Resolved  string `json:"resolved,omitempty"`
	Risk      string `json:"risk,omitempty"`
}

// WorkflowRef 是渲染/运行结果中的工作流标识。
type WorkflowRef struct {
	ID           string   `json:"id"`
	Namespace    string   `json:"namespace"`
	Name         string   `json:"name"`
	Version      string   `json:"version"`
	Scope        Scope    `json:"scope"`
	Status       Status   `json:"status"`
	Digest       string   `json:"digest,omitempty"`
	BundleDigest string   `json:"bundle_digest,omitempty"`
	Labels       []string `json:"labels,omitempty"`
}

// ProjectContext 是渲染时注入的项目/需求上下文。
type ProjectContext struct {
	ID     string `json:"id"`
	Title  string `json:"title"`
	Batch  string `json:"batch,omitempty"`
	Status string `json:"status,omitempty"`
	Path   string `json:"path"`
}

// ResolvedDoc 是按稳定 ID 解析后的文档引用。
type ResolvedDoc struct {
	ID      string `json:"id"`
	Kind    string `json:"kind,omitempty"`
	Version string `json:"version,omitempty"`
	Status  string `json:"status,omitempty"`
	Scope   string `json:"scope,omitempty"`
	Path    string `json:"path"`
}

// RenderResult 是 render 的输出：prompt + 上下文 + 解析后的绑定。
type RenderResult struct {
	Workflow     WorkflowRef                `json:"workflow"`
	Project      *ProjectContext            `json:"project,omitempty"`
	Inputs       map[string]any             `json:"inputs,omitempty"`
	Bindings     map[string]ResolvedBinding `json:"bindings,omitempty"`
	Prompt       string                     `json:"prompt"`
	References   []string                   `json:"references,omitempty"`
	Helpers      []string                   `json:"helpers,omitempty"`
	Docs         []string                   `json:"docs,omitempty"`
	DocRefs      []string                   `json:"doc_refs,omitempty"`
	ResolvedDocs []ResolvedDoc              `json:"resolved_docs,omitempty"`
	Dir          string                     `json:"dir,omitempty"`
}

// MarshalJSON 保证空 bindings 输出为 {} 而不是 null（便于 Agent 消费）。
func (r RenderResult) MarshalJSON() ([]byte, error) {
	type alias RenderResult
	v := alias(r)
	if v.Inputs == nil {
		v.Inputs = map[string]any{}
	}
	if v.Bindings == nil {
		v.Bindings = map[string]ResolvedBinding{}
	}
	return json.Marshal(v)
}
