package workflow

import (
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

var (
	semverRE  = regexp.MustCompile(`^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$`)
	clauseRE  = regexp.MustCompile(`^(>=|<=|==|!=|>|<|=|\^|~)?(v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)$`)
	extIDDeps = regexp.MustCompile(`^[a-z][a-z0-9-]*$`)
)

type parsedSemver struct {
	core [3]int
	pre  []string
}

func parseSemver(value string) (parsedSemver, error) {
	var out parsedSemver
	m := semverRE.FindStringSubmatch(strings.TrimSpace(value))
	if m == nil {
		return out, fmt.Errorf("非法 SemVer 版本: %q", value)
	}
	for i := 0; i < 3; i++ {
		n, _ := strconv.Atoi(m[i+1])
		out.core[i] = n
	}
	if m[4] != "" {
		for _, ident := range strings.Split(m[4], ".") {
			if ident == "" {
				return out, fmt.Errorf("非法 SemVer 预发布标识: %q", value)
			}
		}
		out.pre = strings.Split(m[4], ".")
	}
	return out, nil
}

func compareParsed(a, b parsedSemver) int {
	for i := 0; i < 3; i++ {
		if a.core[i] != b.core[i] {
			if a.core[i] < b.core[i] {
				return -1
			}
			return 1
		}
	}
	if len(a.pre) == 0 && len(b.pre) == 0 {
		return 0
	}
	if len(a.pre) == 0 {
		return 1
	}
	if len(b.pre) == 0 {
		return -1
	}
	for i := 0; i < len(a.pre) && i < len(b.pre); i++ {
		ai, aerr := strconv.Atoi(a.pre[i])
		bi, berr := strconv.Atoi(b.pre[i])
		aNum, bNum := aerr == nil, berr == nil
		var cmp int
		switch {
		case aNum && bNum:
			if ai < bi {
				cmp = -1
			} else if ai > bi {
				cmp = 1
			}
		case aNum && !bNum:
			cmp = -1
		case !aNum && bNum:
			cmp = 1
		default:
			cmp = strings.Compare(a.pre[i], b.pre[i])
		}
		if cmp != 0 {
			return cmp
		}
	}
	if len(a.pre) < len(b.pre) {
		return -1
	}
	if len(a.pre) > len(b.pre) {
		return 1
	}
	return 0
}

// CompareSemver compares two semantic versions.
func CompareSemver(a, b string) (int, error) {
	pa, err := parseSemver(a)
	if err != nil {
		return 0, err
	}
	pb, err := parseSemver(b)
	if err != nil {
		return 0, err
	}
	return compareParsed(pa, pb), nil
}

func constraintClauses(alternative string) []string {
	return strings.FieldsFunc(strings.TrimSpace(alternative), func(r rune) bool { return r == ' ' || r == '\t' || r == ',' || r == '\n' })
}

// ValidateVersionConstraint validates a dependency range expression.
func ValidateVersionConstraint(constraint string) error {
	if strings.TrimSpace(constraint) == "" || strings.TrimSpace(constraint) == "*" {
		return nil
	}
	for _, alt := range strings.Split(constraint, "||") {
		clauses := constraintClauses(alt)
		if len(clauses) == 0 {
			return fmt.Errorf("非法版本约束: %q", constraint)
		}
		for _, clause := range clauses {
			if clause == "*" {
				continue
			}
			m := clauseRE.FindStringSubmatch(clause)
			if m == nil {
				return fmt.Errorf("非法版本约束: %q", constraint)
			}
			if _, err := parseSemver(m[2]); err != nil {
				return fmt.Errorf("非法版本约束: %q", constraint)
			}
		}
	}
	return nil
}

func bumpCore(core [3]int, which string) string {
	switch which {
	case "major":
		return fmt.Sprintf("%d.0.0", core[0]+1)
	case "minor":
		return fmt.Sprintf("%d.%d.0", core[0], core[1]+1)
	default:
		return fmt.Sprintf("%d.%d.%d", core[0], core[1], core[2]+1)
	}
}

func matchClause(version, clause string) (bool, error) {
	if clause == "" || clause == "*" {
		return true, nil
	}
	m := clauseRE.FindStringSubmatch(clause)
	if m == nil {
		return false, fmt.Errorf("非法版本约束子句: %q", clause)
	}
	op := m[1]
	if op == "" {
		op = "=="
	}
	cmp, err := CompareSemver(version, m[2])
	if err != nil {
		return false, err
	}
	switch op {
	case "=", "==":
		return cmp == 0, nil
	case "!=":
		return cmp != 0, nil
	case ">=":
		return cmp >= 0, nil
	case "<=":
		return cmp <= 0, nil
	case ">":
		return cmp > 0, nil
	case "<":
		return cmp < 0, nil
	case "^", "~":
		if cmp < 0 {
			return false, nil
		}
		base, _ := parseSemver(m[2])
		upper := "0.0.1"
		if op == "^" {
			switch {
			case base.core[0] > 0:
				upper = bumpCore(base.core, "major")
			case base.core[1] > 0:
				upper = bumpCore(base.core, "minor")
			default:
				upper = bumpCore(base.core, "patch")
			}
		} else {
			upper = bumpCore(base.core, "minor")
		}
		c, _ := CompareSemver(version, upper)
		return c < 0, nil
	}
	return false, fmt.Errorf("不支持的版本约束运算符: %q", op)
}

// VersionSatisfies reports whether version meets the SemVer range constraint.
func VersionSatisfies(version, constraint string) (bool, error) {
	if _, err := parseSemver(version); err != nil {
		return false, err
	}
	if err := ValidateVersionConstraint(constraint); err != nil {
		return false, err
	}
	if strings.TrimSpace(constraint) == "" || strings.TrimSpace(constraint) == "*" {
		return true, nil
	}
	for _, alt := range strings.Split(constraint, "||") {
		ok := true
		for _, clause := range constraintClauses(alt) {
			match, err := matchClause(version, clause)
			if err != nil || !match {
				ok = false
				break
			}
		}
		if ok {
			return true, nil
		}
	}
	return false, nil
}
