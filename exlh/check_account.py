import MetaTrader5 as mt5
import json

with open("config.json", "r", encoding="utf-8") as f:
    cfg = json.load(f)

print("正在初始化 MT5...")
if not mt5.initialize(path=cfg["path"]):
    print(f"initialize 失败: {mt5.last_error()}")
    exit(1)

print("正在登录...")
if not mt5.login(cfg["login"], password=cfg["password"], server=cfg["server"]):
    print(f"login 失败: {mt5.last_error()}")
    mt5.shutdown()
    exit(1)

print("\n===== MT5 终端信息 =====")
term = mt5.terminal_info()
if term:
    print(f"  公司     : {term.company}")
    print(f"  名称     : {term.name}")
    print(f"  路径     : {term.path}")
    print(f"  已连接   : {term.connected}")

print("\n===== 账户信息 =====")
acc = mt5.account_info()
if acc:
    print(f"  账号     : {acc.login}")
    print(f"  姓名     : {acc.name}")
    print(f"  服务器   : {acc.server}")
    print(f"  货币     : {acc.currency}")
    print(f"  余额     : {acc.balance:.2f}")
    print(f"  净值     : {acc.equity:.2f}")
    print(f"  保证金   : {acc.margin:.2f}")
    print(f"  可用保证金: {acc.margin_free:.2f}")
    print(f"  杠杆     : 1:{acc.leverage}")
    print(f"  账户类型 : {'模拟' if acc.trade_mode == mt5.ACCOUNT_TRADE_MODE_DEMO else '真实'}")
else:
    print(f"  获取账户信息失败: {mt5.last_error()}")

mt5.shutdown()
print("\n完成。")

