"""Deterministic task partition and report-driven repair selection.

No source locators, answer values or gold labels are used to plan jobs.
A repair is a fresh research task, not a reuse of prior evidence.
"""
from copy import deepcopy
from dataclasses import dataclass

from benchmarks import document_evidence_v3 as rules


@dataclass
class Task:
    id: str
    parent: str
    questions: list
    contract: dict

    @property
    def members(self):
        return {(q["field_id"], n) for q in self.questions
                for n in self.contract["fields"][q["field_id"]]["members"]}


def plan(batches, contract, granularity):
    if granularity not in ("batch","field","member"):
        raise ValueError("Unknown granularity")
    tasks=[]
    for parent,questions in batches:
        if granularity=="batch":
            tasks.append(Task(parent,parent,questions,contract))
            continue
        for q in questions:
            fid=q["field_id"]
            spec=contract["fields"][fid]
            groups=[list(spec["members"])] if granularity=="field" else [[n] for n in spec["members"]]
            for names in groups:
                sub=deepcopy(contract)
                field=deepcopy(spec)
                field["members"]={n:field["members"][n] for n in names}
                sub["fields"]={fid:field}
                question=deepcopy(q)
                if granularity=="member":
                    question["question"] += " Research only this requested member: "+names[0].replace("_"," ")+"."
                suffix=fid if granularity=="field" else fid+"."+names[0]
                tasks.append(Task(parent+"--"+suffix,parent,[question],sub))
    if len({t.id for t in tasks})!=len(tasks):
        raise ValueError("Duplicate task IDs")
    return tasks


def aggregate(rows, contract=None):
    """One answer per field; restore cross-field coverage after splitting.

    Task reports remain immutable. This is a derived report view, not an
    evidence merge across attempts.
    """
    by={}
    for row in rows:
        for a in row["answers"]:
            dst=by.setdefault(a["field_id"],{"field_id":a["field_id"],"members":{}})
            for name,m in a["members"].items():
                if name in dst["members"]:
                    raise ValueError("Overlapping task members")
                dst["members"][name]=deepcopy(m)
    result=list(by.values())
    for a in result:
        rules.field_status(a)
    rules.coverage(result)
    if contract is not None:
        for a in result:
            missing=sorted(set(contract["fields"][a["field_id"]]["members"])-set(a["members"]))
            a["unattempted_members"]=missing
            if missing and a["status"]=="found":
                a["status"]="partial"
    return result


def repair_targets(report, known):
    """Use only status/identity, never prior proposals, locators or model text."""
    if report.get("benchmark")!="docling_unified":
        raise ValueError("Repair source must be a unified report")
    # Prefer the cross-field view when available.
    answers=report.get("aggregated_answers")
    if answers is None:
        answers=aggregate(report["batches"])
    targets=set()
    for a in answers:
        for name,m in a["members"].items():
            key=(a["field_id"],name)
            if key not in known:
                raise ValueError("Repair report member not in current questionnaire")
            if m["status"]!="proposed":
                targets.add(key)
    return targets
