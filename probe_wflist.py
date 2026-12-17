import requests, sys
sys.stdout.reconfigure(encoding='utf-8')
proxies={'http':'http://127.0.0.1:7890','https':'http://127.0.0.1:7890'}
H={'User-Agent':'Mozilla/5.0','Accept':'application/vnd.github+json'}
# workflows 列表 (能看出 workflow 是否被 GitHub 识别)
r=requests.get('https://api.github.com/repos/2489742701/MyselfNet/actions/workflows', headers=H, proxies=proxies, timeout=30)
print('workflows:', r.status_code, r.json())
