#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
altek_potential.py — оценка потенциала клиентов АЛТЭК по ИНН.
Цепочка данных: DaData (статус, ОКВЭД, адрес) -> ГИР БО bo.nalog.gov.ru (выручка, прибыль).
ГИР БО — первоисточник бухотчётности (бесплатно, без ключа); DaData — до 10 000 запр./день бесплатно.

Использование:
  python3 altek_potential.py --selftest
  python3 altek_potential.py --inn 7707083893 5906151181
  python3 altek_potential.py --input clients.xlsx --out result.xlsx
Ключ DaData: env DADATA_TOKEN или ключ "dadata_token" в /srv/altek/.secrets.json
Без ключа скрипт работает в деградированном режиме (только ГИР БО).
"""
import argparse, json, os, re, sys, time
from datetime import datetime

try:
    import requests
except ImportError:
    sys.exit("Нужен requests: pip3 install requests")

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) altek-potential/1.0",
      "Accept": "application/json"}
BO = "https://bo.nalog.gov.ru"
SECRETS = "/srv/altek/.secrets.json"

# ---------- Правила АЛТЭК (из методики оценки потенциала) ----------
OKVED_ALWAYS_YES = ["43.21", "46.69.5", "27.12", "27.32", "27.33",
                    "27.40", "35.11", "33.14", "42.21"]
OKVED_WHOLESALE_NEAR = ["46.69", "46.6", "46.7"]   # смежная оптовая: да от 1 млн
OKVED_WHOLESALE_GENERIC = ["46.90"]                 # неспец. оптовая: да от 3 млн
TENDER_BAD_WORDS = ["снаб", "тендер", "поставк", "ресурсоснабжение"]
OKVED_AGENT = ["46.18"]                             # агенты — правило Кляуса
REV_NEAR = 1_000_000
REV_GENERIC = 3_000_000
REV_MANUAL = 5_000_000
REV_FLOOR = 400_000

def get_dadata_token():
    tok = os.environ.get("DADATA_TOKEN")
    if tok:
        return tok
    try:
        with open(SECRETS, encoding="utf-8") as f:
            return json.load(f).get("dadata_token")
    except Exception:
        return None

# ---------- DaData ----------
def dadata_party(inn, token):
    """Организация по ИНН. Возвращает dict или None."""
    if not token:
        return None
    try:
        r = requests.post("https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party",
                          headers={**UA, "Authorization": f"Token {token}",
                                   "Content-Type": "application/json"},
                          json={"query": inn}, timeout=20)
        if r.status_code != 200:
            return {"_error": f"HTTP {r.status_code}"}
        sug = r.json().get("suggestions") or []
        if not sug:
            return None
        d = sug[0]["data"]
        st = (d.get("state") or {}).get("status", "")
        return {
            "name": d.get("name", {}).get("short_with_opf") or d.get("name", {}).get("full_with_opf", ""),
            "status": st,
            "okved": d.get("okved") or "",
            "okved_type": d.get("okved_type") or "",
            "address": (d.get("address") or {}).get("value") or "",
            "kpp": d.get("kpp") or "",
            "ogrn": d.get("ogrn") or "",
        }
    except Exception as e:
        return {"_error": str(e)[:200]}

# ---------- ГИР БО ----------
def _bo_post(url, payload):
    r = requests.post(url, json=payload, headers=UA, timeout=25)
    r.raise_for_status()
    return r.json()

def _find_key(obj, key):
    """Рекурсивный поиск первого значения по имени ключа (структура ответа ГИР БО плавает)."""
    if isinstance(obj, dict):
        if key in obj and isinstance(obj[key], (int, float)):
            return obj[key]
        for v in obj.values():
            hit = _find_key(v, key)
            if hit is not None:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = _find_key(v, key)
            if hit is not None:
                return hit
    return None

def girbo_finance(inn):
    """Выручка/чистая прибыль за 2 последних отчётных года из ГИР БО."""
    org_id = None
    try:
        res = _bo_post(f"{BO}/advanced-search/organizations/search", {"query": inn})
        content = res.get("content") or []
        if content:
            org_id = content[0].get("id")
    except Exception:
        pass
    if org_id is None:  # старый эндпоинт как фолбэк
        try:
            r = requests.get(f"{BO}/nbo/organizations/search", params={"query": inn},
                             headers=UA, timeout=25)
            content = r.json().get("content") or []
            if content:
                org_id = content[0].get("id")
        except Exception as e:
            return {"_error": f"search: {e}"}
    if org_id is None:
        return {"note": "не найдена в ГИР БО (ИП / закрытая / нет отчётности)"}
    try:
        bfo = requests.get(f"{BO}/nbo/organizations/{org_id}/bfo/", headers=UA, timeout=25).json()
    except Exception as e:
        return {"_error": f"bfo: {e}"}
    if not isinstance(bfo, list) or not bfo:
        return {"note": "в ГИР БО нет отчётности"}
    years = {}
    for item in bfo:
        period = str(item.get("period") or "")[:4]
        if period.isdigit():
            years.setdefault(period, item.get("id"))
    out = {}
    for year in sorted(years, reverse=True)[:2]:
        try:
            det = requests.get(f"{BO}/nbo/organizations/{org_id}/bfo/{years[year]}/details",
                               headers=UA, timeout=25).json()
            out[year] = {
                "revenue": _find_key(det, "revenue"),
                "net_profit": _find_key(det, "netProfit"),
            }
        except Exception as e:
            out[year] = {"_error": str(e)[:120]}
        time.sleep(0.4)
    return out

# ---------- Правила потенциала ----------
def potential(status, okved, name, revenue):
    """Возвращает (потенциал, комментарий)."""
    name_l = (name or "").lower()
    okved = (okved or "").strip()
    if status and status != "ACTIVE":
        return "нет", f"статус {status} — ликвидирована/в реорганизации, исключена"
    if any(w in name_l for w in TENDER_BAD_WORDS) or okved in OKVED_AGENT:
        return "нет", "тендерщик/снабженец (правило Кляуса)"
    if any(okved.startswith(c) for c in OKVED_ALWAYS_YES):
        return "да", f"профильный ОКВЭД {okved}"
    if revenue is not None and revenue < REV_FLOOR:
        return "нет", f"оборот {revenue:,.0f} ₽ < 400 тыс. — низкий потенциал (маржа 20% ≈ {revenue*0.2:,.0f} ₽)".replace(",", " ")
    if any(okved.startswith(c) for c in OKVED_WHOLESALE_GENERIC):
        if revenue is not None and revenue >= REV_GENERIC:
            return "да", f"неспец. оптовая {okved}, выручка ≥ 3 млн ₽"
        return "нет", f"неспец. оптовая {okved}, выручка < 3 млн ₽"
    if any(okved.startswith(c) for c in OKVED_WHOLESALE_NEAR):
        if revenue is not None and revenue >= REV_NEAR:
            return "да", f"смежная оптовая {okved}, выручка ≥ 1 млн ₽"
        return "нет", f"смежная оптовая {okved}, выручка < 1 млн ₽"
    if revenue is not None and revenue >= REV_MANUAL:
        return "ручная проверка", f"ОКВЭД {okved or '?'} неспецифичен, но выручка ≥ 5 млн ₽"
    return "[ нужно уточнить ]", f"ОКВЭД {okved or '?'}, выручка {'нет данных' if revenue is None else format(revenue, ',').replace(',', ' ') + ' ₽'}"

# ---------- Ввод ----------
def read_inns(args):
    inns = list(args.inn or [])
    if args.input:
        ext = os.path.splitext(args.input)[1].lower()
        if ext == ".xlsx":
            from openpyxl import load_workbook
            wb = load_workbook(args.input)
            ws = wb.active
            header = [str(c.value or "").strip().lower() for c in ws[1]]
            col = next((i for i, h in enumerate(header) if "инн" in h), None)
            if col is None:
                sys.exit("Не найден столбец с 'ИНН' в заголовке")
            for row in ws.iter_rows(min_row=2):
                v = row[col].value
                if v:
                    inns.append(str(v).strip())
        else:  # csv/txt
            with open(args.input, encoding="utf-8-sig") as f:
                for line in f:
                    for tok in re.split(r"[;,\s]+", line.strip()):
                        if re.fullmatch(r"\d{10}(\d{2})?", tok):
                            inns.append(tok)
    seen, uniq = set(), []
    for i in inns:
        i = re.sub(r"\D", "", i)
        if i and i not in seen:
            seen.add(i); uniq.append(i)
    if args.limit:
        uniq = uniq[:args.limit]
    return uniq

# ---------- Самотест ----------
def selftest(token):
    ok = True
    print("== selftest ==")
    try:
        r = requests.post(f"{BO}/advanced-search/organizations/search",
                          json={"query": "7707083893"}, headers=UA, timeout=20)
        print(f"ГИР БО search: HTTP {r.status_code}")
        if r.status_code == 200 and r.json().get("content"):
            print("ГИР БО: OK, Сбербанк найден")
        else:
            ok = False; print("ГИР БО: ответ без результатов — проверить эндпоинт", r.text[:200])
    except Exception as e:
        ok = False; print(f"ГИР БО: НЕДОСТУПЕН ({e}) — нужен российский IP (запускать на VDS)")
    if token:
        d = dadata_party("7707083893", token)
        print("DaData:", "OK" if d and not d.get("_error") else f"проблема: {d}")
    else:
        print("DaData: ключа нет — деградированный режим (только ГИР БО)")
    return ok

# ---------- main ----------
def main():
    p = argparse.ArgumentParser(description="Оценка потенциала клиентов АЛТЭК по ИНН")
    p.add_argument("--inn", nargs="*", help="ИНН списком")
    p.add_argument("--input", help="xlsx/csv/txt со столбцом ИНН")
    p.add_argument("--out", help="куда писать xlsx (по умолчанию рядом с входом)")
    p.add_argument("--limit", type=int)
    p.add_argument("--delay", type=float, default=1.0, help="пауза между компаниями, сек")
    p.add_argument("--selftest", action="store_true")
    args = p.parse_args()

    token = get_dadata_token()
    if args.selftest:
        sys.exit(0 if selftest(token) else 1)

    inns = read_inns(args)
    if not inns:
        sys.exit("Нет ИНН на входе (--inn или --input)")
    print(f"ИНН на обработку: {len(inns)}. DaData: {'да' if token else 'нет ключа'}.")

    rows = []
    for n, inn in enumerate(inns, 1):
        dd = dadata_party(inn, token) if token else None
        gf = girbo_finance(inn)
        name = (dd or {}).get("name", "")
        okved = (dd or {}).get("okved", "")
        status = (dd or {}).get("status", "")
        revs = {y: v.get("revenue") for y, v in gf.items()
                if isinstance(v, dict) and v.get("revenue") is not None}
        last_rev = revs[sorted(revs, reverse=True)[0]] if revs else None
        pot, comment = potential(status, okved, name, last_rev)
        rows.append({
            "ИНН": inn, "Компания": name or "[ нужно уточнить ]",
            "Статус": status or "[ нужно уточнить ]",
            "ОКВЭД": okved, "Адрес": (dd or {}).get("address", ""),
            **{f"Выручка {y}": (revs.get(y) if revs.get(y) is not None else "нет данных")
               for y in sorted(set(list(gf.keys())[:2] + list(revs.keys())), reverse=True)},
            "Потенциал (скрипт)": pot, "Комментарий (скрипт)": comment,
        })
        print(f"[{n}/{len(inns)}] {inn} {name[:40]!r} -> {pot}")
        time.sleep(args.delay)

    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active; ws.title = "Потенциал"
    cols = list(rows[0].keys())
    ws.append(cols)
    for r_ in rows:
        ws.append([r_[c] for c in cols])
    out = args.out or f"потенциал_{datetime.now():%Y%m%d_%H%M}.xlsx"
    wb.save(out)
    print(f"Готово: {out} ({len(rows)} строк)")
    print("ВНИМАНИЕ: скрипт НЕ перезаписывает оценки менеджеров — сверку делать в сводной вручную.")

if __name__ == "__main__":
    main()
