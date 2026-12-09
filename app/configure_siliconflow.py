"""Store the API key interactively in Windows Credential Manager."""

from getpass import getpass

import keyring

from app.agent import ACCOUNT, SERVICE, api_key


def main() -> None:
    print("SiliconFlow API Key 将保存到当前 Windows 用户的凭据管理器。")
    secret = getpass("请输入 API Key（输入不会显示）: ").strip()
    if not secret:
        raise SystemExit("未输入密钥，配置未改变。")
    keyring.set_password(SERVICE, ACCOUNT, secret)
    if not api_key():
        raise SystemExit("保存后无法读取密钥，请检查凭据管理器。")
    print("密钥已保存。服务端会在下一次请求时读取，无需写入项目文件。")


if __name__ == "__main__":
    main()
