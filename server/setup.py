"""Prepare an isolated desktop simulation, leaving any older installation alone."""
import argparse
import os
from pathlib import Path

from simulation import Simulation, SimulationError


def main():
    parser = argparse.ArgumentParser(description="创建独立的本机模拟配置，保留现有 server/.env 和数据卷")
    parser.add_argument("--bind-ip", default="127.0.0.1")
    parser.add_argument("--demo", action=argparse.BooleanOptionalAction, default=None)
    args = parser.parse_args()
    if not args.demo or args.bind_ip != "127.0.0.1":
        parser.error("请使用 --demo 和回环地址 127.0.0.1 初始化本机模拟。")
    try:
        lab = Simulation(Path(__file__).resolve().parent, os.environ)
        lab.initialize()
    except (SimulationError, OSError) as error:
        parser.error(str(error) if isinstance(error, SimulationError) else "无法创建本机私有配置。")
    print(f"本机模拟配置已就绪，项目 {lab.project}，看板 {lab.url}。")


if __name__ == "__main__":
    main()
