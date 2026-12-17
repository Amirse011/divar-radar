import json, subprocess, time, http.cookiejar, urllib.request, os
PROXY=os.environ.get('PROXY_URL') or 'http://hark:'+open('/workspace/work/.divar_proxy_pw').read().strip()+'@62.60.144.148:18765'
UA='Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
D=os.path.abspath(os.environ.get('RADAR_DIR','/workspace/work/divar'))
def refresh():
    cmd=['curl','-s','--max-time','30','-x',PROXY,'-A',UA,'-H','Origin: https://divar.ir','-H','Referer: https://divar.ir/','-H','rid: session','-H','fdi-version: 3.1','-H','st-auth-mode: cookie','-b',f'{D}/cookies.txt','-c',f'{D}/cookies.txt','-X','POST','-o','/dev/null','-w','%{http_code}','https://api.divar.ir/v8/authenticate/session/refresh']
    c=subprocess.run(cmd,capture_output=True,text=True).stdout.strip(); print('session refresh',c); return c=='200'
def req(url, body=None, auth=False, method=None, _r=True):
    c,j=_req(url,body,auth,method)
    if auth and _r and c in (401,403) and refresh(): c,j=_req(url,body,auth,method)
    return c,j
def _req(url, body=None, auth=False, method=None):
    cmd=['curl','-s','--max-time','30','-x',PROXY,'-A',UA,'-H','Origin: https://divar.ir','-H','Referer: https://divar.ir/','-H','Accept: application/json','-w','\n%{http_code}']
    if auth: cmd+=['-b',f'{D}/cookies.txt','-c',f'{D}/cookies.txt']
    if body is not None: cmd+=['-X','POST','-H','content-type: application/json','-d',json.dumps(body)]
    elif method: cmd+=['-X',method]
    out=subprocess.run(cmd+[url],capture_output=True,text=True).stdout
    txt,_,code=out.rpartition('\n')
    try: return int(code), json.loads(txt)
    except Exception: return int(code or 0), txt
def search(city, data, pages=1):
    posts=[]; pag=None
    for _ in range(pages):
        body={"city_ids":[city],"search_data":{"form_data":{"data":data},"server_payload":{"@type":"type.googleapis.com/widgets.SearchData.ServerPayload","additional_form_data":{"data":{"sort":{"str":{"value":"sort_date"}}}}}}}
        if pag: body["pagination_data"]=pag
        c,j=req('https://api.divar.ir/v8/postlist/w/search',body)
        if c!=200: print('search err',c,str(j)[:200]); break
        for w in j.get('list_widgets',[]):
            if w.get('widget_type')=='POST_ROW':
                d=w['data']; posts.append({'token':d.get('token') or d.get('action',{}).get('payload',{}).get('token'),'title':d.get('title'),'mid':d.get('middle_description_text'),'bottom':d.get('bottom_description_text'),'img':d.get('image_url')})
        pag=j.get('pagination',{}).get('data')
        if not j.get('pagination',{}).get('has_next_page'): break
        time.sleep(1.5)
    return posts
