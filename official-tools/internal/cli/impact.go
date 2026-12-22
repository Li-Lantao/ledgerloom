package cli

import (
	"fmt"
	"regexp"
	"strings"

	"ledgerloom-official-tools/internal/contract"
)

var impactKindRE = regexp.MustCompile(`^[a-z][a-z0-9_-]*$`)

// parseImpactFlags parses repeatable dynamic --<kind> <value> flags plus a
// small set of reserved boolean flags. Unknown kind names are data, not code:
// deployments/providers decide which kinds they use.
func parseImpactFlags(args []string, bools map[string]*bool) ([]string, map[string][]string, error) {
	var pos []string
	values := map[string][]string{}
	for i := 0; i < len(args); i++ {
		a := args[i]
		if !strings.HasPrefix(a, "--") {
			if strings.HasPrefix(a, "-") {
				return nil, nil, fmt.Errorf("未知选项 %s", a)
			}
			pos = append(pos, a)
			continue
		}
		name, val, has := strings.Cut(strings.TrimPrefix(a, "--"), "=")
		if ptr, ok := bools[name]; ok {
			if has {
				return nil, nil, fmt.Errorf("--%s 不接受取值", name)
			}
			*ptr = true
			continue
		}
		if !impactKindRE.MatchString(name) {
			return nil, nil, fmt.Errorf("非法影响面类型 %q（需匹配 %s）", name, impactKindRE.String())
		}
		if !has {
			i++
			if i >= len(args) {
				return nil, nil, fmt.Errorf("--%s 缺少取值", name)
			}
			val = args[i]
		}
		if val == "" {
			return nil, nil, fmt.Errorf("--%s 取值为空", name)
		}
		kind := contract.NormalizeImpactKind(name)
		values[kind] = append(values[kind], val)
	}
	return pos, values, nil
}
