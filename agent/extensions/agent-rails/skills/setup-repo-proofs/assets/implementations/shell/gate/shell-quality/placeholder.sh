#!/usr/bin/env bash
set -euo pipefail

usage() {
	printf 'usage: placeholder.sh [--exclude GLOB]... [PATH]...\n%s\n' "$1" >&2
	exit 2
}

excludes=()
paths=()
while [ "$#" -gt 0 ]; do
	case "$1" in
	--exclude)
		[ "$#" -ge 2 ] || usage "--exclude needs a glob"
		excludes+=("$2")
		shift 2
		;;
	-*)
		usage "unknown option: $1"
		;;
	*)
		[ -e "$1" ] || usage "no such path: $1"
		paths+=("$1")
		shift
		;;
	esac
done

shell_script() {
	[ ! -L "$1" ] || return 1
	case "$1" in
	*.sh | *.bash) return 0 ;;
	*/*.* | *.*) return 1 ;;
	esac
	[ -f "$1" ] && head -n 1 "$1" | grep -Eq '^#!.*[/ ](ba)?sh([[:space:]]|$)'
}

tracked_scripts() {
	local path
	while IFS= read -r -d '' path; do
		if shell_script "$path"; then
			printf '%s\n' "$path"
		fi
	done < <(git ls-files -z --cached -- "$@")
}

if [ "${#paths[@]}" -eq 0 ]; then
	paths=(.)
fi
files=()
for path in "${paths[@]}"; do
	if [ -d "$path" ]; then
		while IFS= read -r file; do
			files+=("$file")
		done < <(tracked_scripts "$path")
	else
		files+=("$path")
	fi
done

bundled() {
	case "/$1" in
	*/.git/* | */node_modules/* | /build/* | /dist/* | /.build/*) return 0 ;;
	esac
	return 1
}

excluded() {
	local pattern
	if bundled "${1#./}"; then
		return 0
	fi
	for pattern in "${excludes[@]+"${excludes[@]}"}"; do
		# shellcheck disable=SC2053
		if [[ "${1#./}" == $pattern ]]; then
			return 0
		fi
	done
	return 1
}

scan() {
	awk -v file="$1" '
	function trim(text) {
		sub(/^[ \t]+/, "", text)
		sub(/[ \t]+$/, "", text)
		return text
	}
	function placeholder_text(text) {
		return tolower(text) ~ /(todo|tbd|not (yet )?implemented|unimplemented|implement me)/
	}
	function judge(   count, parts, index_, statement, kept, total) {
		count = split(body, parts, /[;\n]/)
		total = 0
		for (index_ = 1; index_ <= count; index_++) {
			statement = trim(parts[index_])
			if (statement != "") {
				kept[++total] = statement
			}
		}
		if (total == 1 && (kept[1] == ":" || kept[1] == "true")) {
			return 1
		}
		if (total < 1 || total > 2 || kept[1] !~ /^(echo|printf)[ \t]/ || !placeholder_text(kept[1])) {
			return 0
		}
		return total == 1 || kept[2] ~ /^(exit|return)[ \t]+[1-9][0-9]*$/
	}
	function report() {
		if (judge()) {
			printf "%s:%d: CODE.no-placeholder-bodies: function %s has a placeholder body; implement it or delete the function\n", file, start, name
			found = 1
		}
	}
	function header_name(line,   header) {
		header = line
		sub(/^[ \t]*(function[ \t]+)?/, "", header)
		sub(/[ \t]*(\(\))?[ \t]*(\{.*)?$/, "", header)
		return header
	}
	function open_function(rest) {
		depth = 1
		quote = ""
		body = ""
		inside = 1
		pending = 0
		consume(rest)
	}
	function consume(text,   position, character, previous) {
		previous = " "
		for (position = 1; position <= length(text); position++) {
			character = substr(text, position, 1)
			if (quote == "\"" && character == "\\") {
				body = body character substr(text, position + 1, 1)
				position++
				continue
			}
			if (quote != "") {
				if (character == quote) {
					quote = ""
				}
			} else if (character == "\"" || character == "\047") {
				quote = character
			} else if (character == "#" && previous ~ /[ \t;]/) {
				break
			} else if (character == "{") {
				depth++
			} else if (character == "}") {
				depth--
				if (depth == 0) {
					inside = 0
					report()
					return
				}
			}
			body = body character
			previous = character
		}
		body = body "\n"
	}
	inside {
		consume($0)
		next
	}
	pending && /^[ \t]*$/ {
		next
	}
	pending && /^[ \t]*\{/ {
		line = $0
		sub(/^[ \t]*\{/, "", line)
		open_function(line)
		next
	}
	{
		pending = 0
	}
	/^[ \t]*(function[ \t]+[A-Za-z_][A-Za-z0-9_:.-]*[ \t]*(\(\))?|[A-Za-z_][A-Za-z0-9_:.-]*[ \t]*\(\))[ \t]*(\{.*)?$/ {
		name = header_name($0)
		start = NR
		if (index($0, "{") > 0) {
			open_function(substr($0, index($0, "{") + 1))
		} else {
			pending = 1
		}
	}
	END {
		exit found
	}
	' "$1"
}

status=0
for file in "${files[@]+"${files[@]}"}"; do
	if [ -L "$file" ] || excluded "$file"; then
		continue
	fi
	scan "$file" || status=1
done
exit "$status"
