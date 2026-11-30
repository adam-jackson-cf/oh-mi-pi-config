#!/usr/bin/env bats

setup() {
	checker="$BATS_TEST_DIRNAME/../../../gate/shell-quality/placeholder.sh"
	fixtures="$BATS_TEST_DIRNAME/fixtures/placeholder"
}

@test "placeholder bodies are reported with file line and rule" {
	run bash "$checker" "$fixtures/violating/release.sh"
	[ "$status" -eq 1 ]
	[ "${#lines[@]}" -eq 4 ]
	[[ "${lines[0]}" == *"violating/release.sh:2: CODE.no-placeholder-bodies: function publish"* ]]
	[[ "${lines[1]}" == *"release.sh:4: CODE.no-placeholder-bodies: function tag_release"* ]]
	[[ "${lines[2]}" == *"release.sh:9: CODE.no-placeholder-bodies: function notes"* ]]
	[[ "${lines[3]}" == *"release.sh:13: CODE.no-placeholder-bodies: function deploy"* ]]
}

@test "implemented functions pass even when they print, exit or hold braces in strings and comments" {
	run bash "$checker" "$fixtures/compliant/release.sh"
	[ "$status" -eq 0 ]
	[ -z "$output" ]
}

@test "excluded test support and fixture paths are not judged" {
	run bash "$checker" --exclude "*/fixtures/*" "$fixtures/violating/release.sh"
	[ "$status" -eq 0 ]
	[ -z "$output" ]
}

@test "dependency folders are skipped at any depth and build output only at the root" {
	repo="$BATS_TEST_TMPDIR/repo"
	mkdir -p "$repo/tools/node_modules/pkg" "$repo/build" "$repo/src/build"
	for path in tools/node_modules/pkg/install.sh build/release.sh src/build/release.sh; do
		cp "$fixtures/violating/release.sh" "$repo/$path"
	done
	git -C "$repo" init -q
	git -C "$repo" add .
	cd "$repo"
	run bash "$checker"
	[ "$status" -eq 1 ]
	[ "${#lines[@]}" -eq 4 ]
	[[ "$output" != *"node_modules"* ]]
	for line in "${lines[@]}"; do
		[[ "$line" == "src/build/release.sh:"* ]]
	done
}

@test "tracked extensionless scripts with a shell shebang are found without paths" {
	repo="$BATS_TEST_TMPDIR/repo"
	mkdir -p "$repo/bin"
	cp "$fixtures/violating/release.sh" "$repo/bin/release"
	printf 'publish() { :; }\n' >"$repo/bin/notes.txt"
	git -C "$repo" init -q
	git -C "$repo" add .
	cd "$repo"
	run bash "$checker"
	[ "$status" -eq 1 ]
	[ "${#lines[@]}" -eq 4 ]
	[[ "${lines[0]}" == "bin/release:2:"* ]]
}

@test "a missing path or exclude value is a usage error" {
	run bash "$checker" "$fixtures/violatin/release.sh"
	[ "$status" -eq 2 ]
	[[ "$output" == *"no such path"* ]]
	run bash "$checker" --exclude
	[ "$status" -eq 2 ]
	[[ "$output" == *"--exclude needs a glob"* ]]
}

@test "a tracked symlink is skipped, so scripts outside the repository are never read" {
	repo="$BATS_TEST_TMPDIR/repo"
	outside="$BATS_TEST_TMPDIR/outside"
	mkdir -p "$repo" "$outside"
	cp "$fixtures/violating/release.sh" "$outside/vendor.sh"
	ln -s "$outside/vendor.sh" "$repo/vendor.sh"
	ln -s "$outside/vendor.sh" "$repo/deploy"
	git -C "$repo" init -q
	git -C "$repo" add vendor.sh deploy
	cd "$repo"
	run bash "$checker"
	[ "$status" -eq 0 ]
	[ -z "$output" ]
}
