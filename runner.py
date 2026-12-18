#!/usr/bin/env python3
"""GitHub Actions runner: keeps the radar watching for RUN_SECONDS, sends the nightly MelkBan file after Tehran midnight."""
import os, time, datetime as dt
import radar

END = time.time() + int(os.environ.get('RUN_SECONDS', '20400'))

def nightly_due():
    st = radar.load_state(); now = radar.now()
    yday = (now.date() - dt.timedelta(days=1)).isoformat()
    if st.get('last_nightly') != yday and now.hour < 6:
        try: radar.nightly(yday)
        except Exception as e: print('nightly err', e); radar.alert(f'ارسال فایل شبانه ملک‌بان خطا داد: {str(e)[:120]}', 'nightly')
        radar.mutate(lambda s: s.__setitem__('last_nightly', yday))

def force_send():
    for f in radar.CFG.get('force_send', []):
        tk, cat = f['token'], f['cat']
        if tk in radar.load_state().get('sent', {}): continue
        try:
            c, j = radar.req(f'https://api.divar.ir/v8/posts-v2/web/{tk}', auth=True)
            if c != 200: print('force detail', tk, c); continue
            p = radar.parse_post(tk, j); p['cat'] = cat; p['fresh'] = True; p['hints'] = []
            radar.send(V={tk: {'owner': True, 'reason': 'amir'}}, pending=[p], clear_review=False)
        except Exception as e: print('force err', tk, e)

def main():
    if not os.environ.get('TG_TOKEN') or not os.environ.get('PROXY_URL'):
        raise SystemExit('missing TG_TOKEN or PROXY_URL secret')
    hb = radar.load_state().get('heartbeat', 0); gap = (time.time() - hb) / 60
    print(f'start; last check {gap:.0f} min ago')
    if hb and gap > 35: radar.alert(f'رادار {gap:.0f} دقیقه چک نکرده بود و الان دوباره روشن شد.', 'gap', 0)
    # prune old 'seen' entries (older than 10 days) to keep state small
    cut = (radar.now().date() - dt.timedelta(days=10)).isoformat()
    radar.mutate(lambda s: s.__setitem__('seen', {k: v for k, v in s.get('seen', {}).items() if v >= cut}))
    force_send()
    bf = radar.CFG.get('backfill')
    if bf and radar.load_state().get('backfill_done') != bf.get('id'):
        try:
            ch, n = radar.backfill(bf.get('days', 3), bf.get('max_age', 7))
            radar.tg('sendMessage', {'chat_id': radar.load_state()['chat_id'], 'text': f'🔁 بازبینی {bf.get("days", 3)} روز اخیر (با نردبانی‌ها) تموم شد: {ch} آگهی دیگه چک شد، {n} آگهی مالک جدید فرستاده شد.'})
        except Exception as e: print('backfill err', e)
        radar.mutate(lambda s: s.__setitem__('backfill_done', bf.get('id')))
    while time.time() < END - 60:
        nightly_due()
        chunk = int(min(1800, END - time.time() - 30))
        if chunk < 60: break
        try: radar.watch(chunk)
        except Exception as e: print('runner err', e); time.sleep(30)
    print('done')

if __name__ == '__main__':
    main()
