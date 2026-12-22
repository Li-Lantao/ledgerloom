package contract

import (
	"encoding/json"
	"fmt"
	"regexp"
	"strings"
)

// ReqStatus 是需求状态，枚举对齐 meta.schema.json 的 status.enum。
type ReqStatus string

const (
	ReqPlanned  ReqStatus = "planned"
	ReqActive   ReqStatus = "active"
	ReqPaused   ReqStatus = "paused"
	ReqDone     ReqStatus = "done"
	ReqArchived ReqStatus = "archived"
)

// ReqStatuses 按 schema enum 顺序列出全部需求状态。
var ReqStatuses = []ReqStatus{ReqPlanned, ReqActive, ReqPaused, ReqDone, ReqArchived}

// Valid 报告状态是否在枚举内。
func (s ReqStatus) Valid() bool {
	for _, v := range ReqStatuses {
		if s == v {
			return true
		}
	}
	return false
}

// DocKind 是文档类型，枚举对齐 meta.schema.json 的 docs[].kind.enum。
type DocKind string

const (
	DocPRD        DocKind = "prd"
	DocSheet      DocKind = "sheet"
	DocContract   DocKind = "contract"
	DocDesign     DocKind = "design"
	DocDiagram    DocKind = "diagram"
	DocScreenshot DocKind = "screenshot"
	DocTicket     DocKind = "ticket"
	DocOther      DocKind = "other"
)

// DocKinds 按 schema enum 顺序列出全部文档类型。
var DocKinds = []DocKind{DocPRD, DocSheet, DocContract, DocDesign, DocDiagram, DocScreenshot, DocTicket, DocOther}

// Valid 报告文档类型是否在枚举内。
func (k DocKind) Valid() bool {
	for _, v := range DocKinds {
		if k == v {
			return true
		}
	}
	return false
}

var (
	reReqID       = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}-[a-z0-9][a-z0-9-]*$`)
	reBatch       = regexp.MustCompile(`^[0-9]{4}-[0-9]{2}$`)
	reEntrypointK = regexp.MustCompile(`^[a-z][a-z0-9_-]*$`)
)

// Meta 对应需求目录内的 meta.json（人工唯一真源，由 lg 写入）。
type Meta struct {
	SchemaVersion    int                   `json:"schema_version"`
	ID               string                `json:"id"`
	Title            string                `json:"title"`
	Type             string                `json:"type,omitempty"`
	WorkflowBindings []WorkflowBinding     `json:"workflow_bindings,omitempty"`
	Batch            string                `json:"batch"`
	Status           ReqStatus             `json:"status"`
	Owner            string                `json:"owner,omitempty"`
	Domain           []string              `json:"domain,omitempty"`
	Priority         string                `json:"priority,omitempty"`
	Path             string                `json:"path,omitempty"`
	Impact           *Impact               `json:"impact,omitempty"`
	Docs             []Doc                 `json:"docs,omitempty"`
	Entrypoints      map[string]Entrypoint `json:"entrypoints,omitempty"`
	Delivery         *Delivery             `json:"delivery,omitempty"`
	Extra            json.RawMessage       `json:"extra,omitempty"`

	unknown map[string]json.RawMessage
}

// WorkflowBinding 是 Project 与工作流的显式关联；仅存引用，不在 Project 对象内嵌流程内容。
type WorkflowBinding struct {
	Workflow string `json:"workflow"`
	Role     string `json:"role,omitempty"`
}

// Impact 是需求的影响面。五个常用类型保留类型化字段兼容现有调用；
// 任意小写 kind（例如厂商/内部平台资源）通过 Extra 动态承载，核心不认识具体平台名。
type Impact struct {
	Apps   []string                   `json:"-"`
	Pages  []string                   `json:"-"`
	APIs   []string                   `json:"-"`
	Tables []string                   `json:"-"`
	Topics []string                   `json:"-"`
	Extra  map[string]json.RawMessage `json:"-"`
}

// NormalizeImpactKind 把常用单数/复数写法归一到内部单数 kind；其余 kind 原样保留。
func NormalizeImpactKind(kind string) string {
	switch kind {
	case "app", "apps":
		return "app"
	case "page", "pages":
		return "page"
	case "api", "apis":
		return "api"
	case "table", "tables":
		return "table"
	case "topic", "topics":
		return "topic"
	}
	return kind
}

// Values 返回 kind -> 值列表（标准 kind 为单数），用于影响面展示/索引。
func (im *Impact) Values() map[string][]string {
	if im == nil {
		return nil
	}
	out := map[string][]string{}
	add := func(k string, vs []string) {
		if len(vs) > 0 {
			out[k] = append(out[k], vs...)
		}
	}
	add("app", im.Apps)
	add("page", im.Pages)
	add("api", im.APIs)
	add("table", im.Tables)
	add("topic", im.Topics)
	for k, raw := range im.Extra {
		k = NormalizeImpactKind(k)
		var vs []string
		if json.Unmarshal(raw, &vs) == nil {
			if len(vs) > 0 {
				out[k] = append(out[k], vs...)
			}
			continue
		}
		// Legacy hand-written meta may use a scalar string for an extension kind.
		var one string
		if json.Unmarshal(raw, &one) == nil && one != "" {
			out[k] = append(out[k], one)
		}
	}
	return out
}

// Add 追加并去重，返回新增条数。kind 可为标准单数或任意扩展类型。
func (im *Impact) Add(kind string, values []string) int {
	if im == nil {
		return 0
	}
	kind = NormalizeImpactKind(kind)
	var target *[]string
	switch kind {
	case "app":
		target = &im.Apps
	case "page":
		target = &im.Pages
	case "api":
		target = &im.APIs
	case "table":
		target = &im.Tables
	case "topic":
		target = &im.Topics
	default:
		if im.Extra == nil {
			im.Extra = map[string]json.RawMessage{}
		}
		cur := append([]string(nil), im.Values()[kind]...)
		target = &cur
		defer func() {
			if raw, err := json.Marshal(cur); err == nil {
				im.Extra[kind] = raw
			}
		}()
	}
	seen := map[string]bool{}
	for _, v := range *target {
		seen[v] = true
	}
	added := 0
	for _, v := range values {
		if v == "" || seen[v] {
			continue
		}
		seen[v] = true
		*target = append(*target, v)
		added++
	}
	return added
}

// UnmarshalJSON 接收任意 kind -> 字符串数组；标准键归一到类型化字段。
func (im *Impact) UnmarshalJSON(data []byte) error {
	var raw map[string]json.RawMessage
	if err := json.Unmarshal(data, &raw); err != nil {
		return err
	}
	*im = Impact{}
	for k, val := range raw {
		norm := NormalizeImpactKind(k)
		var arr []string
		if json.Unmarshal(val, &arr) == nil {
			im.Add(norm, arr)
			continue
		}
		// Keep non-array extension values intact (legacy hand-written fields);
		// known standard kinds still require arrays.
		switch norm {
		case "app", "page", "api", "table", "topic":
			return fmt.Errorf("impact.%s 必须是字符串数组", k)
		}
		if im.Extra == nil {
			im.Extra = map[string]json.RawMessage{}
		}
		im.Extra[norm] = append(json.RawMessage(nil), val...)
	}
	return nil
}

// MarshalJSON 保留标准复数键，扩展 kind 原样写出。
func (im Impact) MarshalJSON() ([]byte, error) {
	out := map[string]json.RawMessage{}
	put := func(k string, vs []string) {
		if len(vs) > 0 {
			if raw, err := json.Marshal(vs); err == nil {
				out[k] = raw
			}
		}
	}
	put("apps", im.Apps)
	put("pages", im.Pages)
	put("apis", im.APIs)
	put("tables", im.Tables)
	put("topics", im.Topics)
	for k, raw := range im.Extra {
		k = NormalizeImpactKind(k)
		if len(raw) == 0 || string(raw) == "null" {
			continue
		}
		out[k] = raw
	}
	return json.Marshal(out)
}

// Doc 是文档/素材条目。
type Doc struct {
	Title      string  `json:"title"`
	Kind       DocKind `json:"kind"`
	URL        string  `json:"url,omitempty"`
	Local      string  `json:"local,omitempty"`
	Caption    string  `json:"caption,omitempty"`
	ExportedAt string  `json:"exported_at,omitempty"`

	unknown map[string]json.RawMessage
}

// Entrypoint 是 `lg run <req> <task>` 的调用契约。
type Entrypoint struct {
	Cmd  string `json:"cmd"`
	Desc string `json:"desc,omitempty"`

	unknown map[string]json.RawMessage
}

// Delivery 是交付口径（DoD/待确认/风险）。
type Delivery struct {
	DoD           string   `json:"dod,omitempty"`
	OpenQuestions []string `json:"open_questions,omitempty"`
	Risks         []string `json:"risks,omitempty"`
	Notes         string   `json:"notes,omitempty"`

	unknown map[string]json.RawMessage
}

var (
	metaJSONKeys = keySet(
		"schema_version", "id", "title", "type", "workflow_bindings", "batch", "status", "owner", "domain",
		"priority", "path", "impact", "docs", "entrypoints", "delivery", "extra",
	)
	docJSONKeys        = keySet("title", "kind", "url", "local", "caption", "exported_at")
	entrypointJSONKeys = keySet("cmd", "desc")
	deliveryJSONKeys   = keySet("dod", "open_questions", "risks", "notes")
)

// UnmarshalJSON 解析 meta.json，并保留未声明字段以便写回。
func (m *Meta) UnmarshalJSON(data []byte) error {
	type plain Meta
	v, extra, err := decodeWithExtra[plain](data, metaJSONKeys)
	if err != nil {
		return err
	}
	*m = Meta(v)
	m.unknown = extra
	return nil
}

// MarshalJSON 序列化 meta.json，并原样写回未声明字段。
func (m Meta) MarshalJSON() ([]byte, error) {
	type plain Meta
	return marshalWithExtra(plain(m), m.unknown)
}

// UnmarshalJSON 解析文档条目，并保留未声明字段。
func (d *Doc) UnmarshalJSON(data []byte) error {
	type plain Doc
	v, extra, err := decodeWithExtra[plain](data, docJSONKeys)
	if err != nil {
		return err
	}
	*d = Doc(v)
	d.unknown = extra
	return nil
}

// MarshalJSON 序列化文档条目，并原样写回未声明字段。
func (d Doc) MarshalJSON() ([]byte, error) {
	type plain Doc
	return marshalWithExtra(plain(d), d.unknown)
}

// UnmarshalJSON 解析 entrypoint，并保留未声明字段。
func (e *Entrypoint) UnmarshalJSON(data []byte) error {
	type plain Entrypoint
	v, extra, err := decodeWithExtra[plain](data, entrypointJSONKeys)
	if err != nil {
		return err
	}
	*e = Entrypoint(v)
	e.unknown = extra
	return nil
}

// MarshalJSON 序列化 entrypoint，并原样写回未声明字段。
func (e Entrypoint) MarshalJSON() ([]byte, error) {
	type plain Entrypoint
	return marshalWithExtra(plain(e), e.unknown)
}

// UnmarshalJSON 解析 delivery，并保留未声明字段。
func (d *Delivery) UnmarshalJSON(data []byte) error {
	type plain Delivery
	v, extra, err := decodeWithExtra[plain](data, deliveryJSONKeys)
	if err != nil {
		return err
	}
	*d = Delivery(v)
	d.unknown = extra
	return nil
}

// MarshalJSON 序列化 delivery，并原样写回未声明字段。
func (d Delivery) MarshalJSON() ([]byte, error) {
	type plain Delivery
	return marshalWithExtra(plain(d), d.unknown)
}

// Validate 做 meta.json 的语义校验（必填、格式、枚举），对齐 meta.schema.json。
// 字段存在性以外的类型/结构校验由 JSON Schema 兜底（`lg project check --schema`）。
func (m *Meta) Validate() error {
	if m == nil {
		return Problems{{Field: "meta", Detail: "为 nil"}}
	}
	var ps Problems
	checkSchemaVersion(m.SchemaVersion, &ps)
	if !reReqID.MatchString(m.ID) {
		ps = append(ps, Problem{Field: "id", Detail: fmt.Sprintf("%q 不符合 YYYY-MM-<slug>（小写字母/数字/短横线）", m.ID)})
	}
	requireNonEmpty(&ps, "title", m.Title)
	if m.Type != "" {
		if !regexp.MustCompile(`^[a-z][a-z0-9-]*$`).MatchString(m.Type) {
			ps = append(ps, Problem{Field: "type", Detail: fmt.Sprintf("%q 必须匹配 ^[a-z][a-z0-9-]*$", m.Type)})
		}
	}
	seenWorkflow := map[string]bool{}
	for i, wb := range m.WorkflowBindings {
		prefix := fmt.Sprintf("workflow_bindings[%d]", i)
		if strings.TrimSpace(wb.Workflow) == "" || !regexp.MustCompile(`^[a-z][a-z0-9-]*(?:\.[a-z0-9-]+)+$`).MatchString(wb.Workflow) {
			ps = append(ps, Problem{Field: prefix + ".workflow", Detail: "必须是带命名空间的工作流 ID"})
		}
		if seenWorkflow[wb.Workflow] {
			ps = append(ps, Problem{Field: prefix + ".workflow", Detail: fmt.Sprintf("重复绑定工作流 %q", wb.Workflow)})
		}
		seenWorkflow[wb.Workflow] = true
		if wb.Role != "" && wb.Role != "primary" && wb.Role != "secondary" && wb.Role != "supporting" {
			ps = append(ps, Problem{Field: prefix + ".role", Detail: "role 必须为 primary/secondary/supporting"})
		}
	}
	if !reBatch.MatchString(m.Batch) {
		ps = append(ps, Problem{Field: "batch", Detail: fmt.Sprintf("%q 不符合 YYYY-MM", m.Batch)})
	}
	if !m.Status.Valid() {
		ps = append(ps, Problem{Field: "status", Detail: fmt.Sprintf("%q 不在 %v 内", m.Status, ReqStatuses)})
	}
	for i, d := range m.Docs {
		prefix := fmt.Sprintf("docs[%d]", i)
		requireNonEmpty(&ps, prefix+".title", d.Title)
		if !d.Kind.Valid() {
			ps = append(ps, Problem{Field: prefix + ".kind", Detail: fmt.Sprintf("%q 不在 %v 内", d.Kind, DocKinds)})
		}
	}
	for name, ep := range m.Entrypoints {
		if !reEntrypointK.MatchString(name) {
			ps = append(ps, Problem{Field: "entrypoints", Detail: fmt.Sprintf("%q 不符合 ^[a-z][a-z0-9_-]*$", name)})
		}
		requireNonEmpty(&ps, "entrypoints."+name+".cmd", ep.Cmd)
	}
	if len(m.Extra) > 0 {
		var obj map[string]json.RawMessage
		if err := json.Unmarshal(m.Extra, &obj); err != nil {
			ps = append(ps, Problem{Field: "extra", Detail: "必须是 JSON 对象"})
		}
	}
	return ps.Err()
}
