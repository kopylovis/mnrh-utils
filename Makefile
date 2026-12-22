PREFIX ?= $(HOME)/.local
BIN := $(PREFIX)/bin

.PHONY: install uninstall test

install:
	@mkdir -p "$(BIN)"
	@ln -sfn "$(CURDIR)/bin/mnrh" "$(BIN)/mnrh"
	@echo "mnrh -> $(BIN)/mnrh (symlink на проект, правки работают сразу)"

uninstall:
	@rm -f "$(BIN)/mnrh"
	@echo "mnrh удалён из $(BIN)"

test:
	@/usr/bin/python3 -B tests/run.py

.PHONY: test-local
test-local:
	@for t in tests/test_*.py; do /usr/bin/python3 -B "$$t" || exit 1; done
	@bash -n bin/mnrh
	@for f in libexec/mnrh/*.py libexec/mnrh/lib/*.py; do /usr/bin/python3 -m py_compile "$$f" || exit 1; done
	@./bin/mnrh help >/dev/null
	@./bin/mnrh help -a >/dev/null
	@MNRH_NO_MENU=1 ./bin/mnrh >/dev/null
	@./bin/mnrh path clean -n >/dev/null
	@for c in $$(ls libexec/mnrh | sed 's/\..*//' | grep -Ev '^(lib|__pycache__)$$'); do grep -q "	$$c	" share/mnrh/commands.tsv || { echo "нет в commands.tsv: $$c"; exit 1; }; done
	@awk -F'\t' '!/^#/ && $$4 ~ /;;/ { n = split($$4, a, ";;"); for (i = 1; i <= n; i++) if (a[i] ~ /^\|/) { print "в commands.tsv у " $$2 " действие без имени"; bad = 1 } } END { exit bad }' share/mnrh/commands.tsv
	@/usr/bin/python3 libexec/mnrh/lib/launcher.py actions share/mnrh/commands.tsv outdated </dev/null; test $$? -eq 3
	@./bin/mnrh help -a | grep -q "mnrh ports"
	@./bin/mnrh help | grep -q 'mnrh <команда>       без аргументов'
	@./bin/mnrh --version >/dev/null
	@./bin/mnrh ram -n 1 >/dev/null
	@./bin/mnrh ram status -n 1 >/dev/null
	@./bin/mnrh mem status -n 1 >/dev/null
	@./bin/mnrh kotlin -h | grep -q 'kotlin update'
	@./bin/mnrh kotlin status >/dev/null
	@./bin/mnrh kotlin update </dev/null >/dev/null 2>&1; test $$? -eq 2
	@MNRH_PROJECTS=/var/empty ./bin/mnrh kotlin update --all -y --version 2.0.0 | grep -q 'Все проекты уже'
	@./bin/mnrh build-tools -h | grep -q 'build-tools update'
	@./bin/mnrh build-tools status >/dev/null
	@./bin/mnrh build-tools update </dev/null >/dev/null 2>&1; rc=$$?; test $$rc -eq 2 -o $$rc -eq 0
	@MNRH_PROJECTS=/var/empty ./bin/mnrh build-tools clean -y | grep -q 'не трогаю'
	@./bin/mnrh ram -h >/dev/null
	@./bin/mnrh ram clean -h | grep -q -- "--daemons"
	@report=$$(./bin/mnrh ram audit); rc=$$?; \
		test $$rc -eq 0 || { test $$rc -eq 1 && ! /bin/ps -p $$$$ >/dev/null 2>&1 && \
		printf '%s\n' "$$report" | grep -Fq 'запуск ps и top запрещен'; }
	@! ./bin/mnrh ram clean --unknown >/dev/null 2>&1
	@./bin/mnrh fix -h >/dev/null
	@./bin/mnrh sleep -h >/dev/null
	@./bin/mnrh ssh -h >/dev/null
	@./bin/mnrh ports -h >/dev/null
	@./bin/mnrh path -h >/dev/null
	@! ./bin/mnrh path nothing >/dev/null
	@./bin/mnrh uninstall -h >/dev/null
	@./bin/mnrh login -h >/dev/null
	@./bin/mnrh outdated -h >/dev/null
	@./bin/mnrh login >/dev/null
	@./bin/mnrh login status >/dev/null
	@./bin/mnrh path status >/dev/null
	@./bin/mnrh uninstall --orphans -n >/dev/null
	@! ./bin/mnrh uninstall no-such-app-mnrh -n >/dev/null 2>&1
	@./bin/mnrh ports >/dev/null
	@./bin/mnrh ports kill invalid >/dev/null 2>&1; test $$? -ne 0
	@! ./bin/mnrh ssh nothing >/dev/null
	@./bin/mnrh sleep >/dev/null
	@./bin/mnrh sleep status >/dev/null
	@./bin/mnrh nomusic status >/dev/null
	@./bin/mnrh scroll -h >/dev/null
	@./bin/mnrh scroll >/dev/null
	@./bin/mnrh scroll status >/dev/null
	@! ./bin/mnrh scroll nothing >/dev/null
	@swiftc -typecheck -swift-version 5 share/mnrh/scroll/main.swift
	@swiftc -typecheck -swift-version 5 share/mnrh/nomusic/main.swift
	@LC_ALL=ru_RU.UTF-8 ./bin/mnrh ram </dev/null >/dev/null
	@report=$$(LC_ALL=ru_RU.UTF-8 ./bin/mnrh doctor </dev/null); rc=$$?; \
		test $$rc -le 1 && ! printf '%s\n' "$$report" | grep -Eq 'Claude Code|\.claude/' && \
		printf '%s\n' "$$report" | grep -Eq '^Проблем: [0-9]+, предупреждений: [0-9]+$$'
	@./bin/mnrh fix scroll -h >/dev/null
	@! ./bin/mnrh fix nothing >/dev/null
	@./bin/mnrh doctor -h >/dev/null
	@./bin/mnrh disk -h | grep -q "disk snapshots"
	@! ./bin/mnrh disk snapshots -y </dev/null >/dev/null 2>&1
	@./bin/mnrh backup status >/dev/null
	@./bin/mnrh backup mark >/dev/null
	@! ./bin/mnrh backup nothing >/dev/null 2>&1
	@./bin/mnrh sim -h >/dev/null
	@./bin/mnrh gradle -h >/dev/null
	@./bin/mnrh gradle update </dev/null >/dev/null 2>&1; rc=$$?; test $$rc -eq 2 -o $$rc -eq 1 -o $$rc -eq 0
	@test -f share/mnrh/icon.png
	@./bin/mnrh gradle >/dev/null
	@./bin/mnrh gradle status >/dev/null
	@./bin/mnrh sim >/dev/null
	@./bin/mnrh sim status >/dev/null
	@./bin/mnrh disk >/dev/null
	@./bin/mnrh disk status >/dev/null
	@./bin/mnrh disk clean </dev/null >/dev/null; rc=$$?; test $$rc -eq 2 -o $$rc -eq 0
	@./bin/mnrh disk top ~/.gradle -n 3 >/dev/null
	@! ./bin/mnrh disk top /nonexistent-mnrh >/dev/null 2>&1
	@./bin/mnrh doctor >/dev/null; test $$? -le 1
	@./bin/mnrh doctor status >/dev/null; test $$? -le 1
	@! ./bin/mnrh no-such-command >/dev/null 2>&1
	@echo "все проверки пройдены"
