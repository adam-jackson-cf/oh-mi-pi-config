import subprocess


def run_make(target: str) -> None:
    subprocess.run(["make", target], check=True)


def deploy() -> None:
    subprocess.run(["make", "deploy"], check=True)
