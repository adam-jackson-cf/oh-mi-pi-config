#!/usr/bin/env bash
publish() {
	git push origin "$1"
}

tag_release() {
	if [ -z "$1" ]; then
		echo "a release tag is required"
		exit 1
	fi
	git tag "$1"
}

noop_hook() {
	true
	git status --short
}

notify() {
	echo "todo }"
	git log -1 --format='{%h}'
}

banner()
{
	printf '%s\n' "release ready" # no { here
	git describe --tags
}
