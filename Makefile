# Use a locally installed Go toolchain when it is absent from the system PATH.
ifneq ($(wildcard .runtime/go/bin/go),)
export PATH := $(PATH):$(CURDIR)/.runtime/go/bin
endif

.PHONY: demo test package smoke

demo:
	python3 -m cloud.server --demo

test:
	python3 -m unittest discover -s tests -v
	node --check cloud/static/app.js
	cd node/agent && go test ./... && go vet ./...

package:
	./scripts/package.sh
	python3 tests/check_packages.py

smoke:
	./tests/agent-smoke.sh
