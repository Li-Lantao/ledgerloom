SHELL := /bin/bash
BIN := ledgerloom
PKG := ./cmd/ledgerloom
LD := $(shell bash -c 'VER=1.0.0; C=$$(git rev-parse --short HEAD 2>/dev/null || echo none); T=$$(date -u +%Y-%m-%dT%H:%M:%SZ); D=false; [ -z "$$(git status --porcelain 2>/dev/null)" ] || D=true; echo "-X ledgerloom/internal/version.Version=$$VER -X ledgerloom/internal/version.Commit=$$C -X ledgerloom/internal/version.BuildTime=$$T -X ledgerloom/internal/version.Dirty=$$D"')
.PHONY: build check dist-http dist-governance clean
build:
	go build -trimpath -ldflags "$(LD) -s -w" -o $(BIN) $(PKG)
	ln -sfn $(BIN) lg
	cd official-tools && go build -trimpath -ldflags "$(LD:ledgerloom/internal/version=ledgerloom-official-tools/internal/version) -s -w" -o ../official-tools-mcp ./cmd/official-tools-mcp
check:
	go test ./...
	cd official-tools && go test ./...
	gofmt -l . official-tools
dist-http:
	python3 scripts/build-package.py --extension domain-extensions/ledgerloom-http --out dist
dist-governance:
	python3 scripts/build-package.py --workflow workflow-packs/ledgerloom-governance --out dist
clean:
	rm -f $(BIN) lg official-tools-mcp
