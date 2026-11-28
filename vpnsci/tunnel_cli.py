"""`vpnsci tunnel up|down|status|run` 子命令。"""

import json

import typer

from . import tunnel_service
from .config import Config

tunnel_app = typer.Typer(help="易安联隧道(openenlink)管理: 学校 IP + 本地 TLS 指纹直连出版商。",
                         no_args_is_help=True)


@tunnel_app.command("up")
def up():
    """后台启动隧道监管进程(有 systemd 用户单元时交给 systemd)。"""
    config = Config.load()
    if not config.tunnel_command:
        typer.echo("未配置 tunnel_command; 见 config.json 中 tunnel_* 字段。", err=True)
        raise typer.Exit(1)
    typer.echo(tunnel_service.start())


@tunnel_app.command("down")
def down():
    """停止隧道监管进程及 openenlink 子进程。"""
    typer.echo(tunnel_service.stop())


@tunnel_app.command("status")
def status():
    """显示监管状态并经代理做一次健康探测。"""
    info = tunnel_service.status(Config.load())
    typer.echo(json.dumps(info, ensure_ascii=False, indent=2))
    if not info["healthy"]:
        raise typer.Exit(3)


@tunnel_app.command("run")
def run():
    """前台运行监管循环(供 systemd / tunnel up 调用)。"""
    raise typer.Exit(tunnel_service.run_forever(Config.load()))
