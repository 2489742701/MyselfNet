import requests, sys
sys.stdout.reconfigure(encoding='utf-8')
proxies={'http':'http://127.0.0.1:7890','https':'http://127.0.0.1:7890'}
for name in ['windoworld.localhost.cc','windowsworld.localhost.cc','windoworld.localhost.cc.']:
    r=requests.get('https://dns.google/resolve', params={'name':name,'type':'A'}, proxies=proxies, timeout=15)
    j=r.json()
    print(name, 'Status', j.get('Status'), 'Answer', [a.get('data') for a in j.get('Answer',[])])
# 检查 cloudflare DoH 一致性
for name in ['windoworld.localhost.cc']:
    r=requests.get('https://cloudflare-dns.com/dns-query', params={'name':name,'type':'A'}, headers={'Accept':'application/dns-json'}, proxies=proxies, timeout=15)
    j=r.json()
    print('CF', name, 'Status', j.get('Status'), 'Answer', [a.get('data') for a in j.get('Answer',[])])
