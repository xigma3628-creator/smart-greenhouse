"""打包入口：edge.exe（P1 边缘 agent）
构建时 --paths edge，使 drivers/mqtt_link 等成为顶层模块。
运行参数由桌面壳传入：--config <用户目录>/edge-config.yaml
"""
import agent

if __name__ == "__main__":
    agent.main()