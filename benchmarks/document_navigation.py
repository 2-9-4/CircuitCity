"""Immutable revision-scoped document navigator for structured benchmark tasks.

The outline is reconstructed from numbered body headings, not guessed page
numbers from a printed TOC. All coordinates are physical PDF page/line IDs.
Only content actually returned by read tools can be cited.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
import sqlite3
from typing import Any

from pydantic import Field

from benchmarks import run_document_eval_v2 as v2
from benchmarks import document_evidence_v3 as rules
from circuitcity.contracts.artifacts import ArtifactRef
from circuitcity.contracts.tasks import Proposal
from circuitcity.tools.fixtures import SubmitResult
from circuitcity.tools.registry import Registry, ToolContext, ToolError

HEADING = re.compile(r"^\s*(?:Chapter\s+)?(\d+(?:\.\d+){0,5})[.:]\s+([A-Z][^\n]{1,150})\s*$")
DOT_LEADER = re.compile(r"(?:\.\s*){3,}\d+\s*$")
CAPTION = re.compile(r"^\s*(Table|Figure)\s+(\d+(?:\.\d+)*)[.:]?\s*(.*)$",re.I)
TOOLS = ("get_contents_v1","get_section_v1","read_section_v1","read_table_v1",
         "search_document_v1","read_page_v1","submit_result_v1")
INPUT_PATH = "evidence/document-manifest.json"
OUTPUT_PATH = "scratch/questionnaire.json"
OPERATION = "document_questionnaire"
VERSION = "4"
SCHEMA = "document_questionnaire"
SCHEMA_VERSION = 4


@dataclass(frozen=True)
class Section:
    id: str
    title: str
    start: tuple[int,int]
    end: tuple[int,int]  # exclusive
    parent: str | None

    def describe(self):
        return {"id":self.id,"title":self.title,"first_page":self.start[0],
                "first_line":self.start[1],"end_page":self.end[0],"end_line_exclusive":self.end[1]}


class Document:
    def __init__(self,pages):
        self.pages=tuple(tuple(p) for p in pages)
        # Repeated running headers, TOC leaders and table numbers are not sections.
        candidates=[]
        seen=set()
        for page,lines in enumerate(self.pages,1):
            for line,text in enumerate(lines,1):
                m=HEADING.fullmatch(text)
                if not m or DOT_LEADER.search(text) or re.search(r"\s{3,}\d+\s*$",text):
                    continue
                sid,title=m[1],m[2].strip()
                if "." not in sid and not re.match(r"^\s*Chapter\s",text,re.I):
                    continue
                if sid in seen:
                    continue
                seen.add(sid)
                candidates.append((sid,title,(page,line)))
        self.sections={}
        for i,(sid,title,start) in enumerate(candidates):
            end=next((pos for child,_,pos in candidates[i+1:] if not child.startswith(sid+".")),
                     (len(self.pages),len(self.pages[-1])+1))
            parent=sid.rpartition(".")[0] or None
            while parent is not None and parent not in seen:
                parent=parent.rpartition(".")[0] or None
            self.sections[sid]=Section(sid,title,start,end,parent)
        self.captions={}
        for page,lines in enumerate(self.pages,1):
            for line,text in enumerate(lines,1):
                m=CAPTION.fullmatch(text)
                if not m or DOT_LEADER.search(text):
                    continue
                kind=m[1].lower()
                key=f"{kind}-{m[2]}-p{page}l{line}"
                self.captions[key]={"id":key,"kind":kind,"number":m[2],"title":m[3].strip(),
                                    "page":page,"line":line,"section":self.section_at(page,line)}
        self.db=sqlite3.connect(":memory:",check_same_thread=False)
        v2.v1.index_pages(self.db,self.pages)

    def close(self):
        self.db.close()

    def section_at(self,page,line):
        loc=(page,line)
        hits=[s for s in self.sections.values() if s.start<=loc<s.end]
        return max(hits,key=lambda s:len(s.id)).id if hits else None

    def require_section(self,sid):
        if sid not in self.sections:
            raise ToolError("UNKNOWN_SECTION")
        return self.sections[sid]

    def section_bounds(self,sid,page):
        s=self.require_section(sid)
        if not s.start[0]<=page<=s.end[0] or (page==s.end[0] and s.end[1]==1):
            raise ToolError("PAGE_OUTSIDE_SECTION")
        first=s.start[1] if page==s.start[0] else 1
        last=s.end[1]-1 if page==s.end[0] else len(self.pages[page-1])
        if last<first:
            raise ToolError("PAGE_OUTSIDE_SECTION")
        return first,last

    def children(self,sid):
        return [s.describe() for s in self.sections.values() if s.parent==sid]

    def search(self,query,sid,limit):
        terms=list(dict.fromkeys(re.findall(r"[A-Za-z0-9_]+",query)))[:16]
        if not terms:
            raise ToolError("EMPTY_SEARCH")
        expression=" OR ".join('"'+t+'"' for t in terms)
        section=self.require_section(sid) if sid else None
        sql="SELECT page,first,last FROM passages WHERE passages MATCH ?"
        args=[expression]
        if section:
            sql+=" AND page BETWEEN ? AND ?"
            args += [section.start[0],section.end[0]]
        hits=self.db.execute(sql+" ORDER BY bm25(passages),page,first LIMIT 100",args)
        result=[]
        for p,a,b in hits:
            if section:
                try:
                    lo,hi=self.section_bounds(sid,p)
                except ToolError:
                    continue
                a,b=max(a,lo),min(b,hi)
                if b<a:
                    continue
            result.append({"page":p,"first_line":a,"last_line":b,
                           "section":self.section_at(p,a)})
            if len(result)>=limit:
                break
        return result


class Empty(v2.v1.Wire):
    pass


class SectionRequest(v2.v1.Wire):
    section_id: str=Field(min_length=1,max_length=40)
    offset: int=Field(default=0,ge=0)


class PageRequest(v2.v1.Wire):
    page: int=Field(ge=1)
    first_line: int=Field(default=1,ge=1)
    max_lines: int=Field(default=55,ge=1,le=100)


class ReadSectionRequest(PageRequest):
    section_id: str=Field(min_length=1,max_length=40)


class TableRequest(v2.v1.Wire):
    table_id: str=Field(min_length=1,max_length=100)


class SearchRequest(v2.v1.Wire):
    query: str=Field(min_length=1,max_length=200)
    section_id: str|None=None
    limit: int=Field(default=8,ge=1,le=12)


class JsonSubmission(v2.v1.Wire):
    json_text: str=Field(min_length=2,max_length=65536)


def decode_submission(args,model):
    """Keep the authoritative model/schema unchanged, regardless of tool wire."""
    try:
        return v2.parse_response(args.json_text,model)
    except ValueError:
        raise ToolError("SUBMISSION_JSON_INVALID") from None


class Reply(v2.v1.Wire):
    # Tool payload is generated only by the trusted bounded navigator.
    data: dict[str,Any]


class Navigation:
    """One instance per attempt: exact grant, bounded reads, citation ledger."""
    def __init__(self,doc,task_id,ref:ArtifactRef,manifest,model,*,max_bytes=30000):
        self.doc=doc
        self.task_id=task_id
        self.ref=ref
        self.manifest=manifest
        self.model=model
        self.max_bytes=max_bytes
        self.bytes=0
        self.reads=[]
        self.trace=[]

    def scope(self,ctx):
        if (ctx.spec.task_id!=self.task_id or ctx.spec.operation!=OPERATION
                or ctx.spec.operation_version!=VERSION
                or ctx.spec.inputs.artifacts!=(self.ref,)
                or ctx.read(INPUT_PATH,self.ref)!=self.manifest):
            raise ToolError("DOCUMENT_SCOPE_DENIED")

    def reply(self,ctx,name,args,data,span=None):
        self.scope(ctx)
        size=len(v2.v1.stable(data))
        if self.bytes+size>self.max_bytes:
            raise ToolError("DOCUMENT_BYTE_BUDGET")
        self.bytes+=size
        self.trace.append({"tool":name,"arguments":args.model_dump(mode="json"),
                           "response_bytes":size})
        if span is not None:
            self.reads.append(span)
        return Reply(data=data)

    def contents(self,ctx,args):
        return self.reply(ctx,"get_contents_v1",args,{"page_count":len(self.doc.pages),
            "outline_kind":"numbered_body_headings","chapters":self.doc.children(None),
            "note":"Read a section to obtain evidence. Search hits and outline are navigation only."})

    def section(self,ctx,args):
        s=self.doc.require_section(args.section_id)
        children=self.doc.children(s.id)
        captions=[c for c in self.doc.captions.values() if c["section"]==s.id]
        items=[{"type":"section",**c} for c in children]+[{"type":"caption",**c} for c in captions]
        end=min(len(items),args.offset+20)
        if args.offset>len(items):
            raise ToolError("INVALID_OFFSET")
        return self.reply(ctx,"get_section_v1",args,{"section":s.describe(),"items":items[args.offset:end],
            "next_offset":end if end<len(items) else None})

    def _read(self,ctx,name,args,page,first,last,max_bytes=6500):
        if not 1<=page<=len(self.doc.pages) or not 1<=first<=last<=len(self.doc.pages[page-1]):
            raise ToolError("INVALID_PAGE_OR_LINES")
        # Never truncate the text of an individual line; its stable ID identifies all of it.
        remaining=min(max_bytes,self.max_bytes-self.bytes-512)
        if remaining<128:
            raise ToolError("DOCUMENT_BYTE_BUDGET")
        end=first-1
        for i in range(first,last+1):
            trial=v2.render_span(page,first,i,self.doc.pages)
            if len(v2.v1.stable({"text":trial.render()}))>remaining:
                break
            end=i
        if end<first:
            raise ToolError("LINE_TOO_LARGE")
        span=v2.render_span(page,first,end,self.doc.pages)
        data={"page":page,"first_line":first,"last_line":end,"text":span.render(),
              "next_first_line":end+1 if end<len(self.doc.pages[page-1]) else None}
        return self.reply(ctx,name,args,data,span)

    def page(self,ctx,args):
        if args.page>len(self.doc.pages):
            raise ToolError("INVALID_PAGE_OR_LINES")
        last=min(len(self.doc.pages[args.page-1]),args.first_line+args.max_lines-1)
        return self._read(ctx,"read_page_v1",args,args.page,args.first_line,last)

    def read_section(self,ctx,args):
        lo,hi=self.doc.section_bounds(args.section_id,args.page)
        first=max(lo,args.first_line)
        last=min(hi,first+args.max_lines-1)
        return self._read(ctx,"read_section_v1",args,args.page,first,last)

    def table(self,ctx,args):
        c=self.doc.captions.get(args.table_id)
        if c is None or c["kind"]!="table":
            raise ToolError("UNKNOWN_TABLE")
        p,line=c["page"],c["line"]
        # Layout text, not a claim of a general PDF table parser. Continue by page.
        return self._read(ctx,"read_table_v1",args,p,max(1,line-16),
                          min(len(self.doc.pages[p-1]),line+35))

    def search(self,ctx,args):
        return self.reply(ctx,"search_document_v1",args,
                          {"hits":self.doc.search(args.query,args.section_id,args.limit)})

    def spans(self):
        """Merge adjacent ranges that were all actually delivered, never fill gaps."""
        merged=[]
        for s in sorted(self.reads,key=lambda x:(x.page,x.first,x.last)):
            if merged and merged[-1].page==s.page and s.first<=merged[-1].last+1:
                old=merged.pop()
                merged.append(v2.render_span(s.page,old.first,max(old.last,s.last),self.doc.pages))
            else:
                merged.append(s)
        return merged

    def submit(self,ctx,args):
        self.scope(ctx)
        raw=args.model_dump_json().encode()
        artifact=ctx.stage(OUTPUT_PATH,raw)
        proposal=Proposal(payload=artifact.ref,schema_name=SCHEMA,payload_schema_version=SCHEMA_VERSION,
                          format="structured_json")
        sealed=ctx.submit(proposal)
        return SubmitResult(proposal=proposal,artifact=sealed)

    def submit_json(self,ctx,args):
        self.scope(ctx)
        return self.submit(ctx,decode_submission(args,self.model))

    def finish_reading(self,ctx,args):
        if not self.spans():
            raise ToolError("NO_READ_EVIDENCE")
        return self.reply(ctx,"finish_reading_v1",args,{"finished":True})

    def registry(self,*,submission_wire="nested"):
        r=Registry()
        r.register(TOOLS[0],"Read chapter-level table of contents (also in initial task).",Empty,Reply,self.contents)
        r.register(TOOLS[1],"Get a section's child headings and table/figure captions; paginate with offset.",SectionRequest,Reply,self.section)
        r.register(TOOLS[2],"Read physical page lines within the selected section; use first_page from outline.",ReadSectionRequest,Reply,self.read_section)
        r.register(TOOLS[3],"Read bounded layout text around a table caption by ID; use read_page for continuation.",TableRequest,Reply,self.table)
        r.register(TOOLS[4],"Search the entire authorized document or a section; returns ranked page/line locations, not evidence.",SearchRequest,Reply,self.search)
        r.register(TOOLS[5],"Read a bounded range of physical page lines; follow cross-references.",PageRequest,Reply,self.page)
        if submission_wire=="nested":
            r.register(TOOLS[6],"Submit the exact required nullable typed questionnaire; cite only lines returned by read tools.",self.model,SubmitResult,self.submit)
        elif submission_wire=="json-string":
            r.register(TOOLS[6],"Submit one json_text string containing the complete questionnaire JSON object. The host strictly checks all required fields and types; cite only lines returned by read tools.",JsonSubmission,SubmitResult,self.submit_json)
        elif submission_wire=="native-final":
            r.register("finish_reading_v1","Finish navigation after reading relevant source lines. Do not submit answers; the host performs extraction.",Empty,Reply,self.finish_reading)
        else:
            raise ValueError("Unknown submission wire")
        return r


def reject_text_placeholders(answers):
    # V3 mistakenly allowed a quoted "null" as a proposed textual answer.
    for a in answers:
        for name,m in a["members"].items():
            v=m.get("value")
            if m["status"]=="proposed" and isinstance(v,str) and v.strip().casefold() in {
                "null","none","n/a","unknown","not stated","not specified","insufficient evidence"
            }:
                a["members"][name]={"status":"unresolved","value":None,
                                     "reason":"TEXT_PLACEHOLDER","rejected_proposal":m}
        rules.field_status(a)
    return answers
