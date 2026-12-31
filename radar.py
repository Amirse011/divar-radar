#!/usr/bin/env python3
"""MelkBan Radar: Divar -> Telegram.  Usage:
  radar.py collect            -> fetch new posts (yesterday..today), write pending.json for review
  radar.py send verdicts.json -> {"token": {"owner": true/false, "reason": "..."}}; sends owners to Telegram
  radar.py nightly [YYYY-MM-DD] -> send MelkBan JSON of that Gregorian (Tehran) day's owner listings (default: day that just ended)
"""
import sys, os, json, re, time, uuid, subprocess, datetime as dt, io, html as H
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from divar_lib import req, PROXY, UA
import jdatetime
from zoneinfo import ZoneInfo

D = os.path.abspath(os.environ.get('RADAR_DIR', '/workspace/work/divar'))
TZ = ZoneInfo('Asia/Tehran')
TG = 'https://api.telegram.org/bot' + os.environ.get('TG_TOKEN', '__SAVED_KEY__')
CFG = json.load(open(os.environ.get('RADAR_CONFIG', f'{D}/config.json')))
STATE_F = f'{D}/state.json'
STORE = f'{D}/store'; os.makedirs(STORE, exist_ok=True)
MAX_PER_CAT = 10**6  # backlog cap (20) done 2026-12-17; new posts always sent

FA = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
def en(s): return (s or '').translate(FA)
def fa(s): return str(s).translate(str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹'))
def toint(s):
    m = re.sub(r'[^\d]', '', en(s)); return int(m) if m else 0
def now(): return dt.datetime.now(TZ)

def load_state():
    s = json.load(open(STATE_F)) if os.path.exists(STATE_F) else {}
    s.setdefault('seen', {}); s.setdefault('sent', {}); s.setdefault('chat_id', CFG.get('chat_id')); s.setdefault('file_code', 2000)
    return s
def save_state(s): json.dump(s, open(STATE_F, 'w'), ensure_ascii=False, indent=1)
def mutate(fn):
    import fcntl
    with open(f'{D}/.state.lock', 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        s = load_state(); fn(s); save_state(s)
        fcntl.flock(lk, fcntl.LOCK_UN)

# ---------- search ----------
def form_data_for(url):
    cache = CFG.setdefault('_form_cache', {})
    if url in cache: return cache[url]
    out = subprocess.run(['curl', '-s', '--max-time', '30', '-x', PROXY, '-A', UA, url], capture_output=True, text=True).stdout
    m = re.search(r'window\.__PRELOADED_STATE__\s*=\s*(.+?);?\s*</script>', out, re.S)
    st = json.loads(m.group(1)); t = json.dumps(st, ensure_ascii=False)
    i = t.find('"form_data_json"'); fd = json.loads(json.loads('{' + t[i:t.find('", "', i) + 1] + '}')['form_data_json'])
    ci = re.search(r'"cities": \["(\d+)"\]', t).group(1)
    cache[url] = {'city': ci, 'data': fd['data']}
    json.dump(CFG, open(os.environ.get('RADAR_CONFIG', f'{D}/config.json'), 'w'), ensure_ascii=False, indent=1)
    return cache[url]

SF = [0]
def search(city, data, max_pages=4, deep=False, label=''):
    toks, pag = [], None
    for _ in range(max_pages):
        body = {"city_ids": [city], "search_data": {"form_data": {"data": data}, "server_payload": {"@type": "type.googleapis.com/widgets.SearchData.ServerPayload", "additional_form_data": {"data": {"sort": {"str": {"value": "sort_date"}}}}}}}
        if pag: body["pagination_data"] = pag
        c, j = req('https://api.divar.ir/v8/postlist/w/search', body)
        if c == 0 or c >= 500:  # relay/network hiccup (code 0 = curl got no answer): retry once
            time.sleep(3); c, j = req('https://api.divar.ir/v8/postlist/w/search', body)
        if c != 200:
            print('search error', label, c, str(j)[:200]); SF[0] += 1
            if SF[0] >= 4: alert(f'جستجوی دیوار چند بار پشت سر هم جواب نداد (کد {c})؛ شاید رله یا دیوار مشکل دارد.', 'search')
            break
        SF[0] = 0
        old = 0
        for w in j.get('list_widgets', []):
            if w.get('widget_type') == 'POST_ROW':
                d = w['data']; tk = d.get('token') or d.get('action', {}).get('payload', {}).get('token')
                if tk: toks.append(tk)
                b = d.get('bottom_description_text') or ''
                if 'روز پیش' in b or 'هفته' in b or 'ماه' in b: old += 1
        pag = j.get('pagination', {}).get('data')
        if deep:
            old = sum(1 for w in j.get('list_widgets', []) if w.get('widget_type') == 'POST_ROW' and re.search(r'هفته|ماه', (w['data'].get('bottom_description_text') or '')))
        if old >= 5 or not j.get('pagination', {}).get('has_next_page'): break
        time.sleep(1.2)
    return list(dict.fromkeys(toks))

# ---------- detail ----------
def parse_post(tk, j):
    p = {'token': tk, 'url': f'https://divar.ir/v/{tk}', 'rows': {}, 'features': [], 'extra': {}, 'images': []}
    p['category'] = j.get('category'); p['city'] = (j.get('city') or {}).get('name', '')
    p['contact_uuid'] = (j.get('contact') or {}).get('contact_uuid')
    seo = (j.get('seo') or {}).get('title', '')
    m = re.search(r'-\s*(\d+|[۰-۹]+)\s+(\S+)\s+(\d+|[۰-۹]+)\s*$', seo)
    months = ['فروردین','اردیبهشت','خرداد','تیر','مرداد','شهریور','مهر','آبان','آذر','دی','بهمن','اسفند']
    p['date'] = None
    if m and m.group(2) in months:
        g = jdatetime.date(int(en(m.group(3))), months.index(m.group(2)) + 1, int(en(m.group(1)))).togregorian()
        p['date'] = g.isoformat()
    for s in j.get('sections', []):
        for w in s.get('widgets', []):
            wt, d = w['widget_type'], w.get('data', {})
            if wt == 'LEGEND_TITLE_ROW': p['title'] = d.get('title', ''); p['subtitle'] = d.get('subtitle', '')
            elif wt == 'EXPANDABLE_SECTION' and s['section_name'] == 'TITLE' and not p.get('posted'): p['posted'] = d.get('title', '')
            elif wt == 'DESCRIPTION_ROW' and s['section_name'] == 'DESCRIPTION': p['description'] = d.get('text', '')
            elif wt == 'IMAGE_CAROUSEL': p['images'] = [i['image']['url'] for i in d.get('items', []) if i.get('image', {}).get('url')]
            elif wt == 'GROUP_INFO_ROW':
                for i in d.get('items', []): p['rows'][i.get('title')] = i.get('value')
            elif wt == 'UNEXPANDABLE_ROW': p['rows'][d.get('title')] = d.get('value')
            elif wt == 'GROUP_FEATURE_ROW':
                for i in d.get('items', []): p['features'].append(i.get('title'))
            elif wt == 'SELECTOR_ROW' and 'ویژگی' in d.get('title', ''):
                wl = d.get('action', {}).get('payload', {}).get('modal_page', {}).get('widget_list', [])
                last = None
                for x in wl:
                    xd = x.get('data', {})
                    if x['widget_type'] == 'UNEXPANDABLE_ROW': p['extra'][xd.get('title')] = xd.get('value')
                    elif x['widget_type'] == 'DESCRIPTION_ROW': last = xd.get('text')
                    elif x['widget_type'] == 'WRAPPER_ROW' and last:
                        p['extra'][last] = '، '.join(c.get('text', '') for c in xd.get('chip_list', {}).get('chips', [])); last = None
                    elif x['widget_type'] == 'FEATURE_ROW': p['features'].append(xd.get('title'))
            elif wt == 'MAP_ROW':
                loc = d.get('location', {}); pt = (loc.get('exact_data') or loc.get('fuzzy_data') or {}).get('point')
                if pt: p['lat'], p['lng'] = pt.get('latitude'), pt.get('longitude')
            elif wt == 'WRAPPER_ROW' and s['section_name'] == 'TAGS':
                p['tags'] = [c.get('text') for c in d.get('chip_list', {}).get('chips', [])]
    loc = re.sub(r'^.*?پیش در\s*|^.*?\sدر\s', '', p.get('posted', ''))
    p['location'] = loc.strip()
    p['features'] = list(dict.fromkeys(f for f in p['features'] if f))
    rel = p.get('posted', '').split(' در ')[0]
    p['fresh'] = any(w in rel for w in ('لحظات', 'دقایق', 'دقیقه', 'ساعت', 'ربع', 'دیروز')) or bool(re.search(r'(^|\s)(۱|1)\s*روز', rel))
    if not p['fresh']:
        m2 = re.search(r'([0-9۰-۹]+)\s*روز', rel)
        p['fresh'] = bool(m2 and int(en(m2.group(1))) <= 7) or 'هفته پیش' in rel and not re.search(r'[2-9۲-۹]\s*هفته', rel)
    return p

AGENCY_WORDS = ['بدون هزینه', 'بدون کمیسیون', 'کارشناس', 'کلید موجود', 'کلید در', 'دفتر', 'موارد مشابه', 'فایل‌های', 'مشاور', 'املاک', 'آژانس', 'کمیسیون', 'کد ', 'کد:', 'فایل', 'همکاری', 'گروه', 'مشاوره', 'بازدید با هماهنگی', 'کد0', 'کد۰']
def hints(p):
    t = (p.get('title', '') + '\n' + p.get('description', ''))
    h = [w.strip() for w in AGENCY_WORDS if w in t]
    if re.search(r'(املاک|همکار|مشاور)\S*\s*(تماس\s*)?(نگیرند|نگیرید|نگیره|تماس نگیرد|ممنوع)', t): h.append('«املاک تماس نگیرد» (به نظر امیر نشانه املاک)')
    if p['rows'].get('تصویر‌ها برای همین ملک است؟') == 'خیر' or p['rows'].get('تصویر\u200cها برای همین ملک است؟') == 'خیر': h.append('عکس‌ها مال همین ملک نیست')
    return h

def collect(pages=4, quiet=False):
    st = load_state(); today = now().date(); yday = today - dt.timedelta(days=1)
    pending = []
    for cat in CFG['categories']:
        f = form_data_for(cat['url'])
        sent_cnt = sum(1 for v in st['sent'].values() if v['cat'] == cat['key'] and v['date'] in (today.isoformat(), yday.isoformat()))
        toks = search(f['city'], f['data'], pages, label=cat['key'])
        new = [t for t in toks if t not in st['seen']]
        if not quiet or new: print(cat['key'], 'found', len(toks), 'new', len(new), 'sent(yday+today)', sent_cnt)
        for tk in new:
            c, j = req(f'https://api.divar.ir/v8/posts-v2/web/{tk}', auth=True); time.sleep(0.8)
            if c != 200:
                print(' detail err', tk, c)
                if c in (401, 403): alert('ورود به حساب دیوار منقضی شده یا مسدود است؛ برای ورود دوباره به Hark سر بزن.', 'auth')
                continue
            p = parse_post(tk, j); p['cat'] = cat['key']
            try: note_poster(p)
            except Exception as e: print('poster err', e)
            _d = p.get('date') or today.isoformat()
            mutate(lambda s: s.setdefault('seen', {}).__setitem__(tk, _d))
            if not p['fresh']: continue
            p['hints'] = hints(p); pending.append(p)
    for q in ('retry', 'review'):
        for tk, p in list(st.get(q, {}).items()):
            if tk in st['sent']: continue
            if all(x['token'] != tk for x in pending): pending.append(p)
    def _clean(s):
        for q in ('retry', 'review'):
            for tk in list(s.get(q, {})):
                if tk in s['sent']: s[q].pop(tk)
    mutate(_clean)
    json.dump(pending, open(f'{D}/pending.json', 'w'), ensure_ascii=False, indent=1)
    if quiet: return pending
    for p in pending:
        print(f"\n### {p['token']} [{p['cat']}] {p.get('title')} | {p['date']} | hints={p['hints']}\n{(p.get('description') or '')[:400]}")
    print('\nPENDING', len(pending))
    if not pending: print('NOTHING NEW')
    return pending

# ---------- telegram ----------
def tg(method, data=None, files=None):
    cmd = ['curl', '-s', '--max-time', '120', f'{TG}/{method}']
    for k, v in (data or {}).items(): cmd += ['-F', f'{k}={v}' if not isinstance(v, (dict, list)) else f'{k}={json.dumps(v, ensure_ascii=False)}']
    for k, path in (files or {}).items(): cmd += ['-F', f'{k}=@{path}']
    out = subprocess.run(cmd, capture_output=True, text=True).stdout
    try: return json.loads(out)
    except Exception: return {'ok': False, 'raw': out[:300]}

def get_phone(p):
    if not p.get('contact_uuid'): return '', 'no-contact'
    c, j = req(f"https://api.divar.ir/v8/postcontact/web/contact_info_v2/{p['token']}", body={'contact_uuid': p['contact_uuid']}, auth=True)
    if c != 200 or not isinstance(j, dict): return '', f'err{c}'
    if j.get('hip_action'): return '', 'captcha'
    for w in j.get('widget_list') or []:
        ph = w.get('data', {}).get('action', {}).get('payload', {}).get('phone_number')
        if ph: return en(ph), 'ok'
    return '', 'hidden'

def fetch_jpgs(p, n=10):
    from PIL import Image
    paths = []
    for i, u in enumerate(p['images'][:n]):
        fp = f'/tmp/radar_{p["token"]}_{i}.jpg'
        for via in ([], ['-x', PROXY]):
            b = subprocess.run(['curl', '-s', '--max-time', '30', '-A', UA] + via + [u], capture_output=True).stdout
            try:
                Image.open(io.BytesIO(b)).convert('RGB').save(fp, 'JPEG', quality=88); paths.append(fp); break
            except Exception: continue
    return paths

LABEL = {'shop_andisheh': '🏪 مغازه شخصی | اندیشه فاز ۱', 'shop_shahriar': '🏪 مغازه شخصی | شهریار', 'apt_andisheh': '🏠 مسکونی شخصی | اندیشه فاز ۱', 'villa_andisheh3': '🏡 ویلایی شخصی | اندیشه فاز ۳'}

AREA = {'shop_andisheh': ('🏢', 'تجاری', 'اندیشه فاز ۱'), 'shop_shahriar': ('🏢', 'تجاری', 'شهریار'), 'apt_andisheh': ('🏠', 'مسکونی', 'اندیشه فاز ۱'), 'villa_andisheh3': ('🏡', 'ویلایی', 'اندیشه فاز ۳')}
SKIP_ROWS = ('متراژ', 'قیمت کل', 'قیمت هر متر', 'تصویر', 'قیمت')
LINE = '━━━━━━━━━━━━━━'

def details(p, phone, ps):
    ic, kind, area = AREA.get(p['cat'], ('🏷', 'ملک', p['cat']))
    r = {**p['rows'], **p['extra']}
    clean = lambda v: H.escape(str(v).replace('\u200f', '').strip())
    def g(k):
        for kk, v in r.items():
            if kk and k in kk and v: return v
        return ''
    L = [f'{ic} <b>آگهی {kind} جدید — {area}</b>', LINE, f"📌 عنوان: {H.escape(p.get('title', ''))}"]
    if g('متراژ'): L.append(f"📐 متراژ: {clean(g('متراژ'))} متر")
    if g('قیمت کل') or g('قیمت'): L.append(f"💰 قیمت کل: ‏{clean(g('قیمت کل') or g('قیمت'))}")
    if g('قیمت هر متر'): L.append(f"📊 قیمت هر متر: ‏{clean(g('قیمت هر متر'))}")
    if p.get('location'): L.append(f"📍 آدرس: {H.escape(p['location'])}")
    for k, v in r.items():
        if not k or not v or any(k.startswith(x) for x in SKIP_ROWS): continue
        L.append(f'▪️ {H.escape(k)}: {clean(v)}')
    if p['features']: L.append('▪️ امکانات: ' + H.escape('، '.join(p['features'])))
    ph = phone or ('فقط از طریق چت دیوار' if ps in ('err404', 'hidden', 'no-contact') else 'نیاز به تایید دستی')
    L += [(f'📞 شماره مالک: +98{str(phone).lstrip("+").removeprefix("98").lstrip("0")}' if phone else f'📞 شماره مالک: <b>{ph}</b>'), LINE, '📝 توضیحات:', H.escape(p.get('description', '')), LINE,
          f"🔗 <a href=\"{p['url']}\">مشاهده آگهی در دیوار</a>",
          f"⏰ زمان استخراج: {fa(jdatetime.datetime.fromgregorian(datetime=now()).strftime('%Y/%m/%d — %H:%M'))}"]
    return '\n'.join(L)

def to_melkban(p, phone, code):
    r = {**p['rows'], **p['extra']}
    def g(*ks):
        for k in ks:
            for kk, v in r.items():
                if kk and k in kk and v: return str(v).strip()
        return ''
    is_shop = p['category'] and 'shop' in p['category'] or 'store' in (p['category'] or '')
    feats = ' '.join(p['features'] + list(p['extra'].values()))
    has = lambda w: any(w in f and 'ندارد' not in f for f in p['features']) or (w in feats and f'{w} ندارد' not in feats)
    ts = int(dt.datetime.fromisoformat(p['date']).replace(tzinfo=TZ).timestamp() * 1000) if p.get('date') else int(time.time() * 1000)
    price = g('قیمت کل', 'قیمت'); price = price.replace('\u200f', '').strip()
    price_fmt = f"\u200e{fa('{:,}'.format(toint(price)).replace(',', '/'))}\u200e تومان" if toint(price) else price
    loc = p.get('location', '')
    rec = {
        'id': str(uuid.uuid5(uuid.NAMESPACE_URL, p['url'])), 'title': p.get('title', ''),
        'type': 'تجاری' if is_shop else 'مسکونی', 'transaction_type': 'فروش', 'transactionType': 'فروش',
        'price': price_fmt, 'mortgage_price': '', 'mortgagePrice': '', 'rent_price': '', 'rentPrice': '',
        'location': f"{p.get('city','')}، {loc}" if p.get('city') and p.get('city') not in loc else loc,
        'city': p.get('city', ''), 'neighborhood': (loc.split('،')[-1].strip() if '،' in loc else loc),
        'owner_name': '', 'ownerName': '', 'owner_phone': phone, 'ownerPhone': phone,
        'beds': toint(g('اتاق')), 'baths': 0, 'area': toint(g('متراژ')), 'land_area': toint(g('متراژ زمین', 'زمین')),
        'year_built': fa(en(g('ساخت'))), 'floor': fa(en(g('طبقه')).split(' ')[0]) if g('طبقه') else '', 'total_floors': (fa(en(g('طبقه')).split('از')[-1].strip()) if 'از' in g('طبقه') else ''),
        'units_per_floor': fa(en(g('واحد در طبقه'))), 'direction': g('جهت'), 'amenities': '، '.join(p['features']),
        'document_type': g('سند'), 'description': p.get('description', ''), 'image_res_id': 2131230872,
        'image_url': p['images'][0] if p['images'] else '', 'imageUrl': p['images'][0] if p['images'] else '',
        'images': ','.join(p['images']), 'photos': ','.join(p['images']),
        'is_archived': False, 'is_featured': False, 'status': 'فعال', 'workspace_id': 'WS-3258',
        'file_code': str(code), 'fileCode': str(code), 'province': 'تهران', 'district': '',
        'map_coordinates': f"{p['lat']},{p['lng']}" if p.get('lat') else '', 'total_units': '', 'sunlight': g('نور'),
        'is_vacant': 'تخلیه' in g('وضعیت'), 'has_tenant': 'مستاجر' in g('وضعیت') or 'مستأجر' in g('وضعیت'),
        'current_mortgage': '', 'current_rent': '', 'contract_end_date': '', 'evacuation_time': '',
        'has_terrace': has('تراس') or has('بالکن'), 'has_yard': has('حیاط'), 'has_package': has('پکیج'), 'has_radiator': has('رادیاتور'),
        'has_cooler': has('کولر'), 'has_underfloor_heating': has('گرمایش از کف'), 'has_video_intercom': has('آیفون تصویری'),
        'has_pool': has('استخر'), 'has_sauna': has('سونا'), 'has_jacuzzi': has('جکوزی'), 'facade_type': g('نمای ساختمان', 'نما'),
        'flooring_material': g('جنس کف'), 'cabinet_type': g('جنس کابینت'), 'has_iranian_toilet': 'ایرانی' in g('سرویس بهداشتی'),
        'has_western_toilet': 'فرنگی' in g('سرویس بهداشتی'), 'completion_certificate': False, 'has_loan': has('وام'),
        'is_exchangeable': 'معاوضه' in p.get('description', ''), 'is_convertible': False, 'passage_width': '', 'frontage_width': '',
        'property_length': '', 'position': '', 'density': '', 'permitted_floors': '', 'footprint_ratio': '', 'usage': '',
        'co_development_potential': False, 'construction_permit': False, 'ceiling_height': '', 'is_free_ceiling': False,
        'entrance_count': '', 'shop_width': '', 'suitable_for': '', 'has_restroom': has('سرویس') or has('دستشویی'),
        'has_water': True if is_shop else False, 'has_electricity': True if is_shop else False, 'has_3phase_electricity': has('سه فاز'),
        'has_gas': has('گاز'), 'has_phone': has('تلفن'), 'goodwill': 'سرقفلی' in p.get('description', '') or 'سرقفلی' in str(r),
        'full_ownership': 'ملکیت' in p.get('description', '') or 'تک' in g('سند'), 'is_negotiable': 'توافق' in p.get('description', '') or 'قابل مذاکره' in p.get('description', ''),
        'parking': has('پارکینگ'), 'elevator': has('آسانسور'), 'storage': has('انباری'),
        'divar_url': p['url'], 'divar_token': p['token'], 'source': 'divar', 'category_key': p['cat'],
        'created_at': ts, 'createdAt': ts, 'updated_at': ts, 'updatedAt': ts,
    }
    return rec

def _norm(t):
    t=str(t or '').replace('\u200c',' ').replace('\u200f','')
    t=t.translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يك','01234567890123456789یک'))
    return re.sub(r'\W+','',t).lower()

def age_min(p):
    rel = (p.get('posted') or '').split(' در ')[0]
    rel = rel.translate(str.maketrans('۰۱۲۳۴۵۶۷۸۹','0123456789'))
    m = re.search(r'(\d+)', rel); n = int(m.group(1)) if m else 1
    if 'لحظات' in rel: return 0
    if 'ربع' in rel: return 15
    if 'نیم ساعت' in rel: return 30
    if 'دقیق' in rel: return n
    if 'ساعت' in rel: return 60*n
    if 'دیروز' in rel or 'روز' in rel: return 1440*n
    return 99999

def fp_title(p):
    r={**p.get('rows',{}),**p.get('extra',{})}
    area=next((v for k,v in r.items() if k and 'متراژ' in k),'')
    price=next((v for k,v in r.items() if k and 'قیمت' in k),'')
    return 't:'+_norm(p.get('title'))+'|'+_norm(area)+'|'+_norm(price)

def fp_desc(p):
    d=_norm(p.get('description'))
    return 'd:'+d[:200] if len(d)>=40 else None

def fp_phone(p,phone):
    r={**p.get('rows',{}),**p.get('extra',{})}
    area=next((v for k,v in r.items() if k and 'متراژ' in k),'')
    return 'p:'+_norm(phone)+'|'+_norm(area) if phone else None

HARD_AGENCY = re.compile(r'(املاک|همکار|مشاور|بنگاه)\S*\s*(محترم\s*)?(لطفا\s*|لطفاً\s*)?(تماس\s*)?(نگیرد|نگیرند|نگیرید|نگیره|ممنوع)|همکاری\s*(نمی\s*شود|نمیشود|نداریم)|بدون\s*(هزینه|کمیسیون)|کد\s*فایل|دفتر\s*:')
def send(verdict_file=None, V=None, pending=None, clear_review=True):
    st = load_state()
    if V is None: V = json.load(open(verdict_file))
    if pending is None: pending = json.load(open(f'{D}/pending.json'))
    if clear_review:
        sigs = st.setdefault('agency_sigs', [])
        for p in pending:
            st.get('review', {}).pop(p['token'], None)
            v = V.get(p['token'])
            if not (v and v.get('owner')):
                lines = [l.strip(' \t"«»|-–—.:') for l in (p.get('description') or '').splitlines() if l.strip()]
                for l in lines[-2:] + [l for l in lines if 'املاک' in l or 'مسکن' in l or '|' in l]:
                    if 4 <= len(l) <= 40 and re.search(r'املاک|مسکن|مشاور|گروه|دفتر|\||کارشناس', l) and l not in sigs: sigs.append(l)
        _pt = [p['token'] for p in pending]
        def _clr(s):
            for t in _pt: s.get('review', {}).pop(t, None)
            s['agency_sigs'] = sigs
        mutate(_clr)
    if not st.get('chat_id'):
        u = tg('getUpdates').get('result', [])
        for x in u:
            m = x.get('message') or x.get('my_chat_member') or x.get('channel_post') or {}
            if m.get('chat'): st['chat_id'] = m['chat']['id']
        _cid = st.get('chat_id')
        if _cid: mutate(lambda s: s.__setitem__('chat_id', _cid))
    if not st.get('chat_id'): print('NO CHAT ID'); return
    today = now().date(); yday = today - dt.timedelta(days=1)
    pending = sorted(pending, key=age_min)  # newest first
    fps = st.setdefault('fps', {})
    for p in pending:
        if p['token'] in st['sent']:
            for f in (fp_title(p), fp_desc(p), fp_phone(p, st['sent'][p['token']].get('phone'))):
                if f: fps.setdefault(f, p['token'])
    for p in pending:
        v = V.get(p['token'])
        if not v or not v.get('owner') or not p.get('fresh') or p['token'] in st['sent']: continue
        if HARD_AGENCY.search((p.get('title') or '') + '\n' + (p.get('description') or '')): print(p['token'], 'BLOCKED agency phrase'); continue
        dup = next((fps[f] for f in (fp_title(p), fp_desc(p)) if f and f in fps and fps[f] != p['token']), None)
        if dup: print(p['token'], 'DUP of', dup); continue
        n = sum(1 for x in st['sent'].values() if x['cat'] == p['cat'] and x['date'] in (today.isoformat(), yday.isoformat()))
        if n >= MAX_PER_CAT: print('cap reached', p['cat']); continue
        if p.get('contact_uuid') in st.get('agency_uuids', {}) and V[p['token']].get('reason') == 'auto': print(p['token'], 'BLOCKED agency poster'); continue
        phone, ps = get_phone(p); time.sleep(1)
        if ps == 'captcha':
            mutate(lambda s: s.setdefault('retry', {}).__setitem__(p['token'], p)); print(p['token'], 'CAPTCHA, retry next run'); continue
        st.get('retry', {}).pop(p['token'], None)
        fpp = fp_phone(p, phone)
        if fpp and fpp in fps and fps[fpp] != p['token']: print(p['token'], 'DUP phone of', fps[fpp]); continue
        pd = re.sub(r'\D', '', en(phone or ''))[-10:]
        if pd:
            ap = st.setdefault('agency_phones', {})
            other = [t for t, v in st['sent'].items() if re.sub(r'\D', '', en(v.get('phone') or ''))[-10:] == pd and t != p['token']]
            if pd in ap or other:
                _v = ap.get(pd) or f"multi-listing {other[:2]}"
                mutate(lambda s: s.setdefault('agency_phones', {}).__setitem__(pd, _v)); print(p['token'], 'BLOCKED agency phone', pd); continue
        imgs = fetch_jpgs(p)
        txt = details(p, phone, ps)
        fits = False  # Telegram collapses long captions; always send full text as its own message
        r = {'ok': True}
        if len(imgs) >= 2:
            media = [{'type': 'photo', 'media': f'attach://f{i}'} for i in range(len(imgs))]
            if fits: media[0].update({'caption': txt, 'parse_mode': 'HTML'})
            r = tg('sendMediaGroup', {'chat_id': st['chat_id'], 'media': media}, {f'f{i}': x for i, x in enumerate(imgs)})
        elif imgs:
            d = {'chat_id': st['chat_id']}
            if fits: d.update({'caption': txt, 'parse_mode': 'HTML'})
            r = tg('sendPhoto', d, {'photo': imgs[0]})
        if r.get('ok') and (not imgs or not fits):
            rid = r['result'][0]['message_id'] if isinstance(r.get('result'), list) else (r.get('result') or {}).get('message_id')
            d = {'chat_id': st['chat_id'], 'text': txt[:4090], 'parse_mode': 'HTML', 'link_preview_options': {'is_disabled': True}}
            if rid: d['reply_parameters'] = {'message_id': rid}
            r = tg('sendMessage', d)
        print(p['token'], 'phone', ps, 'imgs', len(imgs), 'tg', r.get('ok'), r.get('description', ''))
        if r.get('ok'):
            st['file_code'] += 1
            rec = to_melkban(p, phone, st['file_code'])
            day = now().date().isoformat()
            sf = f'{STORE}/{day}.json'; arr = json.load(open(sf)) if os.path.exists(sf) else []
            arr.append(rec); json.dump(arr, open(sf, 'w'), ensure_ascii=False, indent=1)
            st['sent'][p['token']] = {'cat': p['cat'], 'date': p['date'], 'sent_day': day, 'phone_status': ps, 'phone': phone}
            _rec = {'cat': p['cat'], 'date': p['date'], 'sent_day': day, 'phone_status': ps, 'phone': phone, 'cu': p.get('contact_uuid'), 'tail': [l.strip() for l in (p.get('description') or '').splitlines() if l.strip()][-2:]}
            try:
                tg('sendMessage', {'chat_id': st['chat_id'], 'text': f"⬆️ {H.escape((p.get('title') or '')[:60])}", 'parse_mode': 'HTML',
                                   'reply_markup': {'inline_keyboard': [[{'text': '❌ املاکه', 'callback_data': f"ag:{p['token']}"}, {'text': '✅ مالکه', 'callback_data': f"ok:{p['token']}"}]]}})
            except Exception as e: print('kb err', e)
            _fps = {f: p['token'] for f in (fp_title(p), fp_desc(p), fpp) if f}
            def _sent(s):
                s['file_code'] = max(s.get('file_code', 0), st['file_code'])
                s['sent'][p['token']] = _rec
                s.setdefault('fps', {}).update(_fps)
            mutate(_sent)
        for x in imgs:
            try: os.remove(x)
            except Exception: pass
        time.sleep(2)

def nightly(day=None):
    st = load_state()
    if not day: day = (now() - dt.timedelta(minutes=30)).date().isoformat()
    sf = f'{STORE}/{day}.json'; arr = json.load(open(sf)) if os.path.exists(sf) else []
    seen_k = set(); uniq = []
    for a in arr:
        k1 = ('d', _norm(a.get('description'))[:200]); k2 = ('p', _norm(a.get('owner_phone')), str(a.get('area'))) if a.get('owner_phone') else None
        if k1 in seen_k or (k2 and k2 in seen_k): continue
        seen_k.add(k1); k2 and seen_k.add(k2); uniq.append(a)
    arr = uniq
    t = now(); jd = jdatetime.date.fromgregorian(date=dt.date.fromisoformat(day))
    doc = {'app': 'MelkBan', 'app_version': '12.0', 'export_date': t.strftime('%Y/%m/%d %H:%M:%S'), 'export_timestamp': int(t.timestamp() * 1000),
           'workspace_id': 'WS-3258', 'properties': arr, 'clients': [], 'commissions': []}
    fp = f'{D}/exports/MelkBan_Divar_{day}_full.json'; os.makedirs(os.path.dirname(fp), exist_ok=True)
    json.dump(doc, open(fp, 'w'), ensure_ascii=False, indent=2)
    cnt = {}
    for a in arr: cnt[a['category_key']] = cnt.get(a['category_key'], 0) + 1
    cap = f"📦 <b>خروجی روزانه ملک‌بان</b>\n📅 {fa(jd.strftime('%Y/%m/%d'))}\n🏷 {fa(len(arr))} آگهی مالک\n" + '\n'.join(f"{LABEL.get(k,k)}: {fa(v)}" for k, v in cnt.items())
    r = tg('sendDocument', {'chat_id': st['chat_id'], 'caption': cap, 'parse_mode': 'HTML'}, {'document': fp})
    print('nightly', day, len(arr), r.get('ok'), r.get('description', ''))

def alert(text, key='gen', every=3600):
    st = load_state(); last = st.setdefault('alerts', {}).get(key, 0)
    if time.time() - last < every: return
    r = tg('sendMessage', {'chat_id': st['chat_id'], 'text': '⚠️ رادار دیوار: ' + text})
    mutate(lambda s: s.setdefault('alerts', {}).__setitem__(key, time.time())); print('alert', key, r.get('ok'))

# ---------- owner / agency classifier (v2, 2026-12-18) ----------
# Owner offering commission to agencies ("if sold by local agencies, 2% is paid") = owner sign (Amir, 2026-12-18)
OWNER_COMMISSION = re.compile(r'(دوستان\s*|همکاران\s*)?(مشاور(ین|ان)?\s*)?(املاک|مشاورین|مشاوران|همکاران)\s*(محترم\s*)?(هم|نیز)\s*(می\s*توانند|می‌توانند|میتوانند|میتونن|می‌تونن)[^.\n]{0,30}|(در\s*صورت|اگر|چنانچه)[^.\n]{0,60}(املاک|دفاتر|دفتر|مشاور|بنگاه)[^.\n]{0,80}(کمیسیون|درصد|حق\s*الزحمه|پورسانت)[^.\n]{0,40}|(کمیسیون|پورسانت|حق\s*الزحمه)[^.\n]{0,30}(به\s*)?(املاک|همکاران|مشاور)[^.\n]{0,30}(پرداخت|داده|میدم|می‌دهم|میدهم)[^.\n]{0,20}')
STRONG_AGENCY = re.compile(r'کارشناس\s*(تخصصی|ملک|املاک|ارشد)|مشاور\s*(تخصصی|ارشد|شما)|[\u0600-\u06FF]+\s*هستم\s*[،,]?\s*(کارشناس|مشاور)|کارشناس\s*(فروش|فایل|ملک|املاک)?\s*[:：]|کارشناس\s*فروش|مشاور\s*(فروش|املاک|ملک|شما)|مشاورین|مشاوران|دپارتمان|گروه\s*(املاک|مسکن|ساختمانی|مشاوره)|(املاک|مسکن|مشاور\s*املاک)\s+[\u0600-\u06FF]{2,}\s*(\n|$|\||،)|آژانس|بنگاه|فایل(‌|\s)?(های)?\s*(مشابه|بیشتر|دیگر|متنوع)|سایر\s*فایل|موارد\s*(مشابه|دیگر)|کد\s*(ملک|آگهی)?\s*[:：]?\s*[0-9۰-۹]{2,}|بازدید\s*همه\s*روزه|همین\s*(الان|حالا)\s*تماس|مشاوره\s*(رایگان|تخصصی)|در\s*خدمت\s*شما\s*هستیم|با\s*ما\s*تماس|تیم\s*(ما|فروش|املاک)|اینستاگرام|پیج|کانال|اینستا|instagram|@[A-Za-z_]{3,}')
OWNER_WORDS = re.compile(r'مالک\s*(هستم|هستیم)|مالکم|خود\s*مالک|از\s*مالک|مستقیم(\s*از)?\s*مالک|توسط\s*مالک|آگهی\s*شخصی|صاحب\s*(ملک|مغازه|واحد)\s*(هستم|ام)|بدون\s*واسطه|بدون\s*دخالت\s*املاک|میفروشم|می‌فروشم|می\s*فروشم|به\s*(علت|دلیل)\s*(مهاجرت|نیاز|بدهی|جابجایی|جابه\s*جایی|خرید)|نیاز\s*مالی|خودم|ساکن\s*(هستم|هستیم)|منزل\s*خودم')
SOFT_AGENCY = re.compile(r'فوری|ویژه|استثنایی|استثنائی|بی‌نظیر|بی\s*نظیر|فرصت|سرمایه\s*گذاری|سرمایه‌گذاری|لوکیشن|از\s*دست\s*ند|اطلاعات\s*بیشتر|هماهنگی|خانم\s|آقای\s|خرید\s*=|بازدید\s*=|\||✨|واتس|تلگرام|سایت|همکار')
EMO = '✅⭕❇✨⭐🔸🔹💎🌟🏆📣🔥⚜▪↙❌❗⬅🔴🟢🔵☑✔💥🏢🏠📞☎📍♦▫❤◾◽🔶🔷👈👌🌹'

def classify(p, st=None):
    """returns (verdict, reasons): verdict in owner / agency / unsure"""
    st = st or load_state()
    title = p.get('title') or ''; d = p.get('description') or ''
    t = title + '\n' + d
    R = []
    # remove the owner-commission sentence first, so its words (املاک/کمیسیون/دفاتر) don't count against it
    own_com = OWNER_COMMISSION.search(t)
    tc = OWNER_COMMISSION.sub(' ', t) if own_com else t
    # --- hard agency ---
    if HARD_AGENCY.search(tc): return 'agency', ['hard phrase']
    m = STRONG_AGENCY.search(tc)
    if m: return 'agency', [f'strong: {m.group(0)[:30]}']
    if any(g in d for g in st.get('agency_sigs', [])): return 'agency', ['learned signature']
    cu = p.get('contact_uuid')
    if cu and cu in st.get('agency_uuids', {}): return 'agency', ['poster is a known agency']
    if cu:
        others = [k for k in st.get('uuids', {}).get(cu, []) if k != p['token']]
        if others: return 'agency', [f'same poster has other listings {others[:2]}']
    if re.search(r'(09|۰۹)[0-9۰-۹]{9}', tc): return 'agency', ['phone number in text']
    emo = sum(tc.count(e) for e in EMO)
    if emo >= 5: return 'agency', [f'{emo} decorative emoji']
    if p['rows'].get('تصویر‌ها برای همین ملک است؟') == 'خیر' or p['rows'].get('تصویر\u200cها برای همین ملک است؟') == 'خیر': return 'agency', ['photos not of this property']
    # --- soft scoring ---
    soft = len(set(x.group(0) for x in SOFT_AGENCY.finditer(tc))) + (1 if emo >= 2 else 0) + (1 if len(t) > 900 else 0)
    soft += len([h for h in hints({**p, 'title': title, 'description': OWNER_COMMISSION.sub(' ', d)}) if 'نظر امیر' not in h])
    own = (3 if own_com else 0) + (2 if OWNER_WORDS.search(tc) else 0) + (1 if len(d) < 350 and emo == 0 else 0)
    R = [f'own={own}', f'soft={soft}']
    if own_com: R.append('owner offers commission to agencies')
    if soft == 0 or own > soft or (soft == 1 and own >= 1): return 'owner', R
    return 'unsure', R

def auto_owner(p, st=None):
    v, why = classify(p, st)
    p['_why'] = why
    return v == 'owner'

def note_poster(p):
    """remember which listings each poster (contact_uuid) has; a poster with 2+ different listings is an agency"""
    cu = p.get('contact_uuid')
    if not cu: return
    def _m(s):
        u = s.setdefault('uuids', {}); l = u.setdefault(cu, [])
        if p['token'] not in l: l.append(p['token'])
        if len(l) >= 2: s.setdefault('agency_uuids', {})[cu] = l[:5]
    mutate(_m)

# ---------- Telegram bot: feedback buttons + commands ----------
def _learn_agency(tk, st):
    rec = st.get('sent', {}).get(tk) or {}
    def _m(s):
        if rec.get('cu'): s.setdefault('agency_uuids', {})[rec['cu']] = [tk]
        pd = re.sub(r'\D', '', en(rec.get('phone') or ''))[-10:]
        if pd: s.setdefault('agency_phones', {})[pd] = f'amir marked {tk}'
        sigs = s.setdefault('agency_sigs', [])
        for l in rec.get('tail', []):
            l = l.strip(' \t"«»|-–—.:')
            if 6 <= len(l) <= 40 and l not in sigs and not re.fullmatch(r'[0-9۰-۹\s,،.]+', l): sigs.append(l)
        s.setdefault('marked', {})[tk] = 'agency'
    mutate(_m)

def bot_send_link(tk, chat):
    c, j = req(f'https://api.divar.ir/v8/posts-v2/web/{tk}', auth=True)
    if c != 200: tg('sendMessage', {'chat_id': chat, 'text': f'آگهی {tk} باز نشد (کد {c}).'}); return
    p = parse_post(tk, j); p['fresh'] = True; p['hints'] = []
    cat = 'shop_andisheh' if 'مغازه' in (p.get('title') or '') or 'تجاری' in (p.get('title') or '') else 'apt_andisheh'
    p['cat'] = cat
    mutate(lambda s: s.get('sent', {}).pop(tk, None))
    send(V={tk: {'owner': True, 'reason': 'amir-link'}}, pending=[p], clear_review=False)
    if tk not in load_state().get('sent', {}): tg('sendMessage', {'chat_id': chat, 'text': 'این آگهی فرستاده نشد (متنش عبارت قطعی املاک داره یا شماره‌اش مال املاکه).'})

def poll_bot(wait=0):
    st = load_state(); chat = st.get('chat_id')
    if not chat: return
    if 'tg_offset' not in st:  # first time: skip old messages
        old = tg('getUpdates', {'timeout': 0}).get('result') or []
        mutate(lambda s: s.__setitem__('tg_offset', (old[-1]['update_id'] + 1) if old else 0)); return
    r = tg('getUpdates', {'offset': st.get('tg_offset', 0), 'timeout': wait, 'allowed_updates': ['message', 'callback_query']})
    for u in r.get('result', []) or []:
        mutate(lambda s: s.__setitem__('tg_offset', u['update_id'] + 1))
        cq = u.get('callback_query')
        if cq:
            if str((cq.get('message') or {}).get('chat', {}).get('id')) != str(chat): continue
            kind, _, tk = (cq.get('data') or '').partition(':')
            if kind == 'ag':
                _learn_agency(tk, load_state()); msg = 'ثبت شد؛ از این آگهی‌دهنده و این شماره دیگه نمی‌فرستم.'
            else:
                mutate(lambda s: s.setdefault('marked', {}).__setitem__(tk, 'owner')); msg = 'ممنون 👍'
            tg('answerCallbackQuery', {'callback_query_id': cq['id'], 'text': msg})
            m = cq.get('message') or {}
            tg('editMessageText', {'chat_id': chat, 'message_id': m.get('message_id'), 'text': (m.get('text') or '') + ('\n❌ علامت خورد: املاک' if kind == 'ag' else '\n✅ علامت خورد: مالک')})
            continue
        m = u.get('message') or {}
        if str(m.get('chat', {}).get('id')) != str(chat): continue
        t = (m.get('text') or '').strip()
        lk = re.search(r'divar\.ir/v/(?:[^/\s]+/)?([A-Za-z0-9_-]{8})', t)
        if lk:
            tg('sendMessage', {'chat_id': chat, 'text': 'در حال گرفتن آگهی با شماره…'})
            try: bot_send_link(lk.group(1), chat)
            except Exception as e: tg('sendMessage', {'chat_id': chat, 'text': f'خطا: {str(e)[:100]}'})
        elif t.startswith('/status') or t in ('وضعیت', 'status'):
            st = load_state(); today = now().date().isoformat()
            gap = (time.time() - (st.get('heartbeat') or 0)) / 60
            n = sum(1 for v in st['sent'].values() if v.get('sent_day') == today)
            ag = len(st.get('agency_uuids', {})) + len(st.get('agency_phones', {}))
            tg('sendMessage', {'chat_id': chat, 'text': f'✅ رادار روشنه\nآخرین بررسی: {gap:.0f} دقیقه پیش\nارسال امروز: {n} آگهی\nآگهی‌دهنده/شماره املاک شناخته‌شده: {ag}\nهر ۲ دقیقه چک می‌کنم.'})
        elif t.startswith('/start') or t.startswith('/help') or t == 'راهنما':
            tg('sendMessage', {'chat_id': chat, 'text': '🤖 رادار دیوار\n• آگهی‌های مالک (اندیشه فاز ۱ و شهریار) خودکار با عکس و شماره میاد.\n• زیر هر آگهی «❌ املاکه» بزن تا اون آگهی‌دهنده و شماره دیگه نیاد و فیلتر یاد بگیره.\n• لینک هر آگهی دیوار رو بفرستی، با شماره برات می‌فرستمش.\n• /status وضعیت رادار.'})

def backfill(days=3, max_age=7, pages=6):
    """one-off: re-scan the last few days (incl. bumped ads) and send owner ads never sent"""
    st = load_state(); sent_n = 0; checked = 0
    for cat in CFG['categories']:
        f = form_data_for(cat['url'])
        toks = search(f['city'], f['data'], pages, deep=True)
        todo = [t for t in toks if t not in st['sent']]
        print('backfill', cat['key'], 'list', len(toks), 'unsent', len(todo))
        for tk in todo:
            c, j = req(f'https://api.divar.ir/v8/posts-v2/web/{tk}', auth=True); time.sleep(0.8)
            if c != 200: print(' bf detail err', tk, c); continue
            p = parse_post(tk, j); p['cat'] = cat['key']; checked += 1
            mutate(lambda s: s.setdefault('seen', {}).setdefault(tk, p.get('date') or now().date().isoformat()))
            rel = (p.get('posted') or '').split(' در ')[0]
            m = re.search(r'([0-9۰-۹]+)\s*روز', rel)
            age = int(en(m.group(1))) if m else (0 if any(w in rel for w in ('لحظات', 'دقایق', 'دقیقه', 'ساعت', 'ربع', 'دیروز')) else 99)
            if age > max_age: continue
            try: note_poster(p)
            except Exception: pass
            v, why = classify(p, load_state())
            print(' bf', tk, age, 'd', v, why, (p.get('title') or '')[:40])
            if v != 'owner': continue
            p['fresh'] = True; p['hints'] = []
            before = len(load_state()['sent'])
            send(V={tk: {'owner': True, 'reason': 'backfill'}}, pending=[p], clear_review=False)
            sent_n += len(load_state()['sent']) - before
    print('backfill done checked', checked, 'sent', sent_n)
    return checked, sent_n

def watch(total=1080, every=120):
    end = time.time() + total
    while time.time() < end:
        t0 = time.time()
        try:
            gap = time.time() - (load_state().get('heartbeat') or 0)
            pend = collect(pages=2 if gap > 600 else 1, quiet=True)
            mutate(lambda s: s.__setitem__('heartbeat', time.time()))
            st = load_state()
            auto = {}
            for p in pend:
                if p['token'] in st.get('sent', {}): continue
                ok = auto_owner(p, st)
                print(now().strftime('%H:%M'), p['token'], 'OWNER' if ok else 'skip', p.get('_why'), (p.get('title') or '')[:40])
                if ok: auto[p['token']] = {'owner': True, 'reason': 'auto'}
            mutate(lambda s: s.__setitem__('review', {}))
            if auto:
                print(now().strftime('%H:%M'), 'auto-send', list(auto))
                send(V=auto, pending=[p for p in pend if p['token'] in auto], clear_review=False)
            if pend: print(now().strftime('%H:%M'), 'review queue', len(load_state().get('review', {})))
            rq = len(load_state().get('retry', {}))
            if rq >= 3: alert(f'{rq} آگهی پشت کپچا/خطای شماره گیر کرده‌اند. لطفاً به Hark سر بزن.', 'captcha')
        except Exception as e:
            print('watch err', e); alert(f'خطا در بررسی آگهی‌ها: {str(e)[:150]}', 'err')
        while time.time() - t0 < every - 3:
            try: poll_bot(int(min(25, max(1, every - (time.time() - t0) - 3))))
            except Exception as e: print('bot err', e); time.sleep(10)

if __name__ == '__main__':
    a = sys.argv[1:]
    if a[0] == 'collect': collect()
    elif a[0] == 'send': send(a[1])
    elif a[0] == 'health':
        hb = load_state().get('heartbeat', 0); gap = (time.time() - hb) / 60
        print(f'last check {gap:.0f} min ago')
        if hb and gap > 35: alert(f'رادار {gap:.0f} دقیقه چک نکرده بود و الان دوباره روشن شد.', 'gap', 0)
    elif a[0] == 'alert': alert(' '.join(a[1:]), 'manual', 0)
    elif a[0] == 'review':
        st = load_state(); pend = list(st.get('review', {}).values())
        json.dump(pend, open(f'{D}/pending.json', 'w'), ensure_ascii=False, indent=1)
        for p in pend: print(f"\n### {p['token']} [{p['cat']}] {p.get('title')} | hints={p['hints']}\n{(p.get('description') or '')[:600]}")
        print('\nREVIEW', len(pend)) if pend else print('NOTHING TO REVIEW')
    elif a[0] == 'watch': watch(int(a[1]) if len(a) > 1 else 1080)
    elif a[0] == 'nightly': nightly(a[1] if len(a) > 1 else None)
