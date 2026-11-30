import subprocess


def run_git(arguments: list[str]) -> str:
    return subprocess.run(["git", *arguments], capture_output=True, text=True, check=True).stdout
