#!/usr/bin/env python3
"""HOLDLE 历史实验客户端 history_replay.py (historical replay client).

Fetch public inputs through the existing data assistant; send directly to the
authenticated replay service. Never generate or choose trade dates locally.
No API key is written to a file or passed as a command-line argument.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import timedelta
import getpass
import json
import math
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlparse
import uuid

import pandas as pd
import requests


def disclosed_dates(df):
    """Latest valid full annual report version; never use a canceled report.

    Current vendor values may reflect a published correction. Conservatively
    do not unlock a corrected report before that version was published.
    """
    found={}
    for r in df.to_dict("records"):
        title=str(r.get("公告标题","")).strip()
        m=re.search(r"(20\d{2})年?年度报告(?:全文)?(?:[（(](?:更新后|修订版|修订后|修订稿|更正版|更正后|修正后|修订|更正)[）)])?$",title)
        if not m or any(x in title for x in ("摘要","已取消","撤销","英文")):
            continue
        y=int(m.group(1))
        timestamp=pd.to_datetime(r.get("公告时间"),errors="coerce")
        if pd.isna(timestamp) or timestamp.year<=y:
            continue
        d=timestamp.strftime("%Y-%m-%d")
        source=str(r.get("公告链接",""))
        host=urlparse(source).hostname or ""
        if not source or not (host=="cninfo.com.cn" or host.endswith(".cninfo.com.cn")):
            continue
        if y not in found or d>found[y][0]:
            found[y]=(d,source)
    return found


def _finite(value):
    try:
        number=float(value)
        return number if math.isfinite(number) else None
    except (ValueError,TypeError):
        return None


def _bs_frame(rs):
    # BaoStock's get_data() uses DataFrame.append on multi-page results,
    # which was removed in pandas 2. Read its public iterator instead.
    if rs.error_code!="0":
        raise RuntimeError("公开证券信息获取失败")
    rows=[]
    while rs.next():
        rows.append(rs.get_row_data())
    return pd.DataFrame(rows,columns=rs.fields)


def forward_bars(bars):
    # datasource returns original AND adjusted prices. Use only qfq_* columns.
    result=bars[["date","qfq_open","qfq_high","qfq_low","qfq_close","volume"]].copy()
    return result.rename(columns={c:c.removeprefix("qfq_") for c in result.columns})


def fetch_dividend_actions(symbol,listing,end):
    """Same public report used by the website standard ex-rights algorithm."""
    url="https://datacenter-web.eastmoney.com/api/data/v1/get"
    params={"reportName":"RPT_SHAREBONUS_DET","columns":"ALL","filter":f'(SECURITY_CODE="{symbol}")',
            "pageNumber":1,"pageSize":500,"sortColumns":"REPORT_DATE","sortTypes":-1}
    headers={"User-Agent":"Mozilla/5.0","Referer":"https://data.eastmoney.com/"}
    records=[]
    pages=1
    page=1
    while page<=pages:
        params["pageNumber"]=page
        response=requests.get(url,params=params,headers=headers,timeout=20)
        response.raise_for_status()
        body=response.json()
        result=body.get("result")
        if body.get("success") is False and result is None and page==1 and "返回数据为空" in str(body.get("message","")):
            return []
        if body.get("success") is not True or not isinstance(result,dict):
            raise RuntimeError("网站同源分红送转明细不可用，不能静默回退等比月K")
        pages=int(result.get("pages") or 1)
        if pages>10:
            raise RuntimeError("分红送转明细分页超限")
        rows=result.get("data")
        if not isinstance(rows,list):
            raise RuntimeError("分红送转明细格式异常")
        records.extend(rows)
        page+=1
    seen={}
    for row in records:
        if not row.get("EX_DIVIDEND_DATE"):
            continue
        dt=str(row["EX_DIVIDEND_DATE"])[:10]
        if not listing<=dt<=end:
            continue
        cash=(_finite(row.get("PRETAX_BONUS_RMB")) or 0)/10
        share=((_finite(row.get("SEND_IT_RATIO")) or 0)+(_finite(row.get("BONUS_IT_RATIO")) or 0))/10
        if cash==0 and share==0:
            continue
        if dt not in seen:
            seen[dt]=[dt,cash,share]
    return [seen[d] for d in sorted(seen)]


def prepare(symbol,end=None,start=None,capital=100000,skill_dir=None):
    if not re.fullmatch(r"[034689]\d{5}",symbol):
        raise ValueError("首版仅支持A股6位股票代码")
    import akshare as ak
    import baostock as bs
    if skill_dir is None:
        skill_dir=Path(__file__).resolve().parents[1]/"skill/holdle-data-skill"
        if not skill_dir.exists():
            skill_dir=Path(__file__).resolve().parent
    sys.path.insert(0,str(skill_dir))
    import holdle_data as hd
    market="sh" if symbol.startswith(("6","9")) else "bj" if symbol.startswith(("4","8")) else "sz"
    # BaoStock provides public listing date, industry and exchange session calendar.
    # No private account is needed. Fail closed if a stock cannot be identified.
    session=bs.login()
    if session.error_code!="0":
        raise RuntimeError("交易日历数据源未就绪")
    try:
        basic=_bs_frame(bs.query_stock_basic(code=market+"."+symbol))
        sector=_bs_frame(bs.query_stock_industry(code=market+"."+symbol))
        if len(basic)!=1 or sector.empty:
            raise RuntimeError("无法核验上市日或行业")
        listing=str(basic.iloc[0]["ipoDate"])
        industry=str(sector.iloc[-1]["industry"])
        if not industry or industry=="nan":
            raise RuntimeError("行业证据缺失")
        today=pd.Timestamp.now(tz="Asia/Shanghai").normalize().tz_localize(None)
        requested=pd.Timestamp(end) if end else (today.to_period("M")-1).end_time.normalize()
        if requested>=today:
            raise ValueError("实验仅使用已完成的历史交易日")
        future=min(requested+pd.Timedelta(days=40),today+pd.Timedelta(days=40))
        calendar=_bs_frame(bs.query_trade_dates(start_date=listing,end_date=future.strftime("%Y-%m-%d")))
        calendar=calendar.loc[calendar.is_trading_day=="1","calendar_date"].astype(str).tolist()
        if not end:
            eligible=[d for d in calendar if pd.Timestamp(d)<=requested]
            if not eligible:
                raise RuntimeError("没有完整历史交易月")
            end=eligible[-1]
        status=_bs_frame(bs.query_history_k_data_plus(
            market+"."+symbol,"date,code,tradestatus",start_date=listing,end_date=end,
            frequency="d",adjustflag="3"))
        if status.empty or status.date.duplicated().any() or not status.tradestatus.isin(["0","1"]).all():
            raise RuntimeError("独立股票交易/停牌状态数据不完整")
        expected={d for d in calendar if listing<=d<=end}
        if set(status.date)!=expected:
            raise RuntimeError("独立股票交易状态未覆盖完整市场交易日")
        suspensions=sorted(status.loc[status.tradestatus=="0","date"].tolist())
        trading=set(status.loc[status.tradestatus=="1","date"].tolist())
        # Cross-check each potentially disclosed annual report through a
        # separate public provider. Its pubDate is a completeness check,
        # not a replacement for the original CNINFO announcement or metrics.
        report_checks=[]
        for year in range(max(2007,int(listing[:4])),int(end[:4])):
            check=_bs_frame(bs.query_profit_data(code=market+"."+symbol,year=year,quarter=4))
            pub=[]
            if not check.empty:
                for row in check.to_dict("records"):
                    t=pd.to_datetime(row.get("pubDate"),errors="coerce")
                    if not pd.isna(t) and t.year>year and str(row.get("statDate"))==f"{year}-12-31":
                        pub.append(t.strftime("%Y-%m-%d"))
            report_checks.append([year,min(pub) if pub else None])
    finally:
        bs.logout()
    bars,meta,factors=hd._ds_load_daily(symbol+"."+market.upper(),adjust="forward",return_factors=True)
    d=forward_bars(bars)
    d.date=pd.to_datetime(d.date).dt.strftime("%Y-%m-%d")
    d=d.loc[d.date<=end].sort_values("date")
    if d.date.duplicated().any():
        raise RuntimeError("行情日期重复，无法核验")
    d=d.loc[~d.date.isin(suspensions)].copy()
    if set(d.date)!=trading:
        raise RuntimeError("日行情缺口与独立交易状态不一致，拒绝模拟")
    if d.empty or d.date.iloc[0]!=listing:
        raise RuntimeError("行情没有覆盖上市首日，无法进行完整历史模拟")
    raw=bars[["date","close"]].copy()
    raw.date=pd.to_datetime(raw.date).dt.strftime("%Y-%m-%d")
    raw=raw.loc[raw.date.isin(trading)].sort_values("date")
    if raw.date.duplicated().any() or list(raw.date)!=list(d.date):
        raise RuntimeError("原始收盘与等比行情日期不一致")
    if factors is None or factors.empty:
        raise RuntimeError("缺少网站D-12所需新浪因子")
    q=factors.loc[factors.kind=="qfq",["date","factor"]].copy()
    q.date=pd.to_datetime(q.date).dt.strftime("%Y-%m-%d")
    q=q.loc[q.date<=end].drop_duplicates("date").sort_values("date")
    d12_actions=fetch_dividend_actions(symbol,listing,end)
    if d.date.iloc[-1]<end:
        # Trading calendar or suspension gaps must be handled explicitly.
        raise RuntimeError("行情没有覆盖指定截止日，请选择实际交易日")
    # CNINFO is used for actual publication dates and report links, not appointment dates.
    announcements=ak.stock_zh_a_disclosure_report_cninfo(
        symbol=symbol,category="年报",start_date=listing.replace("-",""),end_date=today.strftime("%Y%m%d"))
    # Discover even later report revisions to *withhold* today's revised
    # values before the version's actual disclosure. Never use a later
    # version's numbers to qualify an earlier month.
    dates={year:v for year,v in disclosed_dates(announcements).items() if year<int(end[:4])}
    missing_reports=[year for year,publication in report_checks if publication and publication<=end and year not in dates]
    if missing_reports:
        raise RuntimeError("独立来源显示已披露、但原始公告检索缺失的年报："+", ".join(map(str,missing_reports)))
    financials=[]
    facts={int(r["年份"]):r for r in hd.fetch_financials_a(symbol)}
    # Keep disclosed years whose numeric data is unavailable as incomplete;
    # never silently fall back to an older favorable five-year window.
    for year,(disclosed,source) in dates.items():
        row=facts.get(year,{})
        financials.append([year,disclosed,_finite(row.get("roe")),_finite(row.get("gross_margin")),
            _finite(row.get("parent_net_margin")),_finite(row.get("cash_flow")),source])
    if not financials:
        raise RuntimeError("无法核验历史年报的实际披露日期")
    return {"symbol":symbol,"industry":industry,"listing_date":listing,
            "start_date":start or listing,"end_date":end,"adjust":"forward",
            "initial_capital":capital,"daily":d.values.tolist(),
            "calendar":calendar,"suspensions":suspensions,"suspension_source":"BaoStock tradestatus","financials":sorted(financials),"report_checks":report_checks,"report_check_source":"BaoStock profit_data Q4 pubDate",
            "raw_close":raw.values.tolist(),"qfq_factors":q.values.tolist(),"factor_source":"Sina qfq",
            "corporate_actions":d12_actions,"corporate_action_source":"EastMoney RPT_SHAREBONUS_DET"}


async def submit_mcp(payload, question, endpoint, key, round_id):
    """Direct programmatic MCP transport; large data never enters model context."""
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with httpx.AsyncClient(headers={"X-HOLDLE-Key":key},follow_redirects=False,timeout=180) as http:
        async with streamable_http_client(endpoint,http_client=http) as (r,w,_):
            async with ClientSession(r,w,read_timeout_seconds=timedelta(seconds=180)) as session:
                await session.initialize()
                result=await session.call_tool("holdle_history_replay",{
                    "payload":payload,"question":question,"round_id":round_id})
                if result.isError:
                    raise RuntimeError("MCP 历史实验工具返回错误，请确认服务已启用；不自动重试")
                data=result.structuredContent
                if isinstance(data,dict):
                    value=data.get("result",data)
                    if isinstance(value,dict) and "ok" in value:
                        return value
                for content in result.content:
                    if getattr(content,"type",None)=="text":
                        value=json.loads(content.text)
                        if isinstance(value,dict) and "ok" in value:
                            return value
                raise RuntimeError("实验回执无法解析，请勿重复提交")


def submit(payload, question, endpoint, key, round_id):
    url=urlparse(endpoint)
    # Production calls use the already established official MCP address.
    # A loopback test endpoint requires an explicit preview flag and fake key.
    official=url.scheme=="https" and url.netloc=="ai.holdle.com" and url.path=="/mcp"
    local_test=(os.environ.get("HOLDLE_HISTORY_REPLAY_TEST")=="1" and key.startswith("test-")
                and url.scheme=="http" and url.hostname in ("127.0.0.1","localhost")
                and url.path=="/mcp")
    if not (official or local_test) or url.query or url.fragment or url.username or url.password:
        raise ValueError("仅支持官方HOLDLE MCP入口，或明确启用的本机假Key测试")
    return asyncio.run(submit_mcp(payload,question,endpoint,key,round_id))


def main():
    ap=argparse.ArgumentParser(description="HOLDLE-AI 历史交易实验器（测试客户端）")
    ap.add_argument("symbol",nargs="?")
    ap.add_argument("--start")
    ap.add_argument("--end",help="明确历史截止日（交易日）")
    ap.add_argument("--capital",type=float,default=100000)
    ap.add_argument("--payload",type=Path,help="复用已准备的数据，不含Key")
    ap.add_argument("--prepare-only",action="store_true")
    ap.add_argument("--endpoint",default="https://ai.holdle.com/mcp",help="默认官方MCP入口；仅隔离测试时替换为本机URL")
    ap.add_argument("--question")
    ap.add_argument("--round-id",default=None)
    ap.add_argument("--out",type=Path,required=True)
    args=ap.parse_args()
    if args.out.exists():
        ap.error("输出文件已存在；请使用新的路径")
    if args.payload:
        payload=json.loads(args.payload.read_text(encoding="utf-8"))
    else:
        if not args.symbol:
            ap.error("需提供股票代码，或已有数据文件；不指定截止日则回放到最近已完成月")
        payload=prepare(args.symbol,args.end,args.start,args.capital)
    if args.prepare_only:
        result=payload
    else:
        if not args.question:
            ap.error("需要本轮完整问题")
        key=os.environ.get("HOLDLE_API_KEY")
        if not key and sys.stdin.isatty():
            key=getpass.getpass("HOLDLE Key (不回显): ")
        if not key:
            ap.error("未配置 HOLDLE_API_KEY；请使用安全的本地配置")
        rid=args.round_id or str(uuid.uuid4())
        snapshot=args.payload or args.out.with_suffix(".payload.json")
        if not args.payload:
            if snapshot.exists():
                ap.error("数据快照已存在，请换输出路径或用 --payload 复用")
            snapshot.write_text(json.dumps(payload,ensure_ascii=False,allow_nan=False),encoding="utf-8")
        print(f"历史模拟回合ID：{rid}；数据快照：{snapshot}")
        try:
            result=submit(payload,args.question,args.endpoint,key,rid)
        except Exception:
            result={"ok":False,"error":"历史实验传输或回执异常，可能已扣次；勿使用新回合ID盲目重试",
                    "billing_unknown":True,"retry_round_id":rid}
        result["client_round_id"]=rid
    args.out.write_text(json.dumps(result,ensure_ascii=False,allow_nan=False,indent=2),encoding="utf-8")
    print("数据准备完成" if args.prepare_only else ("实验完成" if result.get("ok") else "实验未完成，请查看返回结果"))


if __name__=="__main__":
    main()
