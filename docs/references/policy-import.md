<!--
  Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
  SPDX-License-Identifier: Apache-2.0
-->
# Policy and workflow import

A customer already holds its rules in documents: a policy ("a refund above 100 needs a manager's yes") and a workflow
("tool B only after tool A"). A `policy_importer` plugin reads such a document and writes `machine/v1` tables. Nothing
else changes: a table is still the one runtime form and the one thing the kit checks (see [Verify a spec](verify.md)).
The importer is an untrusted generator. What it writes is read by the loader a hand-written table goes through, and the
kit certifies the importer against the same invariants (`mas-ctl verify --plugin policy_importer odrl`).

```
document (YAML, JSON or BPMN XML)  ->  importer  ->  machine/v1 tables  ->  loader + kit  ->  kernel.add_policy(table)
```

Off unless code uses it: no agent spec, checkpoint or `mas-ctl verify` of an agent reads a document today.

```python
from mas.library.standard.plugins.policy_import.hosting import attach, read_document, tables_of
from mas.library.standard.plugins.policy_import.odrl import OdrlImporter

attach(kernel)  # before the first table: the kernel runs importers' tables (cases, the call's digest, who answered)
for table in tables_of(OdrlImporter(), read_document("refund.policy.yaml")):
    kernel.add_policy(table)
```

The runtime holds only the contract of an importer (`mas.runtime.contracts.policy_importer`: `PolicyImporter` and
`Unsupported`) and the scheduler's hooks the tables stand on. Reading a document, following a process by case, the
numbers a table reads of a call and the check of who answered are the plugin's: `hosting.py` of the library
(`ImportedPolicies`, a policy set that adds those to the runtime's, and `ImportedGovernance`, the governance plugin that
offers a human's answer with the held call and the roles, both put on a kernel by `attach`), built on the public
`PolicySet` and governance chain. A table that is not an importer's takes the runtime's own `kernel.add_policy`.

`docs/examples/refund_documents/run.py` runs both importers on the refund documents with a scripted model (no API key):
a refund before the order is looked up is refused by the workflow, a refund above 100 is held for a manager, a no from
the manager refuses it, a yes from a clerk refuses it too, a yes from a manager lets that one refund run.

## What the tables say, in words

Each table declares `properties`, each with a sentence (`doc`). The kit holds the table to them on every reachable
state, and checks that every input of the table is named by one, so no rule is left unstated. For the refund policy:

* A call to refund where amount is at most 100 is allowed, when no prohibition applies.
* A call to refund where amount is more than 100 is allowed only after a manager said yes to that very call.
* The first call to refund where amount is more than 100 is held, a manager is asked, and the call asked about is kept.
* A manager's yes covers that one call: the next one asks again.
* A manager's yes is taken only when it answers the call that was asked about, and only from a human who holds the role manager.
* A yes from a human who does not hold the role manager never lets the call through.
* A yes to a question nobody asked changes nothing.
* Any other call to refund is refused, a call that lacks an argument a rule reads included: nothing permits it.

A person reads these sentences against the document. That reading is the one step the kit cannot do (level 3 of
[What you can trust](trust.md)): the kit shows the table equals its sentences and the importer's own cases; it does not
show the sentences are what the customer meant.

## `odrl`: a policy

Read: a policy (`@type` `Set` or `Policy`, `uid`) with `permission` and `prohibition` rules. A rule has a `target` (the
name of a tool), `action: use` and `constraint` (a list, all of which must hold). A constraint is `leftOperand` (the
name of an argument of the call, a plain identifier, or a counter, below), `operator` (`eq`, `neq`, `lt`, `lteq`, `gt`,
`gteq`, `isAnyOf`, `isNoneOf`) and `rightOperand` (a number or a text, or a list of them for `isAnyOf` and
`isNoneOf`). A permission may have one `duty` of `action: obtainConsent` with an optional `assignee`, the role the human
who answers must hold. The `@context` may be absent or ODRL's own.

What it compiles to, for each tool the policy names:

* a prohibition whose constraints hold: blocked, and a prohibition wins over any permission;
* a permission whose constraints hold: allowed; with a duty, the first call is held, a human's yes for that call lets
  that one call through, and the yes is spent on it;
* anything else, an argument that is missing or of another type included: blocked. A tool with only prohibitions is
  closed the same way: what no prohibition forbids, and can be read, is allowed.

A tool the policy does not name is not the policy's business: no table speaks, and the strictest answer of the other
tables stands. Adding a table only makes an agent stricter, never looser.

**The role of who answers.** With `assignee: manager` on the duty, a yes counts only when the answer carries that role.
The host puts who answered in `HitlResolve.operator_context`: `operator_id` (the approver's identity) and `roles` (a
list, or one text; the key `role` is read too). The table sees them as `approver` and `roles`. A yes without the role,
or without any identity, is refused: the held call is blocked. The table trusts what the host that builds the answer
put there; a deployment that lets any caller write `operator_context` does not get the check from the table. With no
`assignee` the duty accepts a yes from anyone who may resolve the hold (the old behaviour), and the sentences say "a
human".

**A yes is bound to its call.** The table asks the host for a number that stands for the call (a digest of its tool
and its arguments) and keeps the digest of the call it asked about. The yes counts only when the held call it answers
has that digest (the tool and the arguments of the hold, read from the hold itself); a call with other arguments, such
as a larger amount, asks again and drops the yes. The identity of the hold is not a fact of the call that comes back
for scheduling, so the binding is the held call's tool and arguments, not its hold id.

**Counters.** A constraint may read a total so far, declared at the top of the document:

```yaml
mas:variables:
  refunded: {type: nat, add: {tool: refund, argument: amount}}
permission:
  - {target: refund, action: use, constraint: [{leftOperand: refunded, operator: lteq, rightOperand: 300}]}
```

`refunded` is a number the table keeps: it grows by the `amount` of each `refund` that returns ok. A constraint on it
reads the total refunded so far, before the call. An amount that is not a whole number counts rounded up; a negative
amount, one that is no number, or a missing one counts as larger than any limit, so what follows is refused. A
counter is refused on a prohibition (a rule that closes a tool must not depend on a total) and two permissions of one
tool, one of which reads a counter, must exclude each other on the arguments, or the document is refused.
Only the type `nat` is read; other fields a call carries are not read (below).

Refused by name (an error that quotes the construct): a policy-level `obligation`, any key outside the list above
(`assigner` on a rule, `remedy`, `consequence`, `inheritFrom`, `conflict`, `profile`, `refinement`, `output`, `unit`,
`dataType`), logical constraints (`or`, `and`, `xone`, `andSequence`), an operator or an action that is not listed
(`distribute`, `isAllOf`, `isA`), a duty action other than `obtainConsent`, more than one duty on a permission, duties
that name different roles, a policy type other than `Set` or `Policy` (`Agreement`, `Offer`, `Request`), a `@context`
that is not ODRL's own, a left operand that is a vocabulary term or an IRI (`odrl:dateTime`), a right operand that is not
a plain number or text, a counter that is not declared as `nat` with `add`, a counter on a prohibition, overlapping
permissions that read a counter, a document with no rule.

ODRL's own `conflict` setting defaults to `invalid`: a policy where a permission and a prohibition meet is void. This
importer resolves that meeting in favour of the prohibition and refuses a policy that sets `conflict` itself, so no
document is read with a rule that differs from its own.

## `bpmn`: a workflow

Read: a mapping `process` with BPMN's element names (or the same in BPMN 2.0 XML, below): `startEvent` (one),
`endEvent`, `serviceTask` (`implementation` names the tool), `userTask` (`role`: the role whose yes is asked),
`exclusiveGateway` (`default`: the id of a flow) and `sequenceFlow` (`sourceRef`, `targetRef`, and a
`conditionExpression` on the flows that leave a gateway). A condition reads the arguments of the next call only
(`args.amount > 100`; names, comparisons, `and`, `or`, `not`, `in`). `case` on the process names the argument that
tells one case from another.

What it compiles to: a table whose state is where the process is (`start`, or after a task returned). A call of a tool
the process names is allowed only at a step that expects it, and refused otherwise. A user task on the way holds the
call for a human's yes, bound to that call and, with a `role`, accepted only from a human who holds it (as for `odrl`
above); a yes covers that one call. The process moves on when the result comes back ok; a failed call does not count.
The properties say, for each tool, at which steps it is allowed, which tasks must have returned first (worked out from
the map of steps, not from the rules), that a result out of turn changes nothing, and that the process can always
reach a step where it may end.

**Gateways.** The flows out of an exclusive gateway are tried in the order written, as BPMN says: a flow is taken when
its condition holds and no earlier one did, and the `default` flow when none holds. The ways out are therefore
exclusive by construction. What the importer then checks is that two conditions on the ways to one tool can be told
apart: they must nest, or be proved to exclude each other (conditions that compare one argument with constants). Two
that overlap, or that it cannot decide (an `or`, a call, a comparison of two arguments), are refused by name, naming the
tool. A gateway flow with no condition that is not the default is refused, and so is a `default` that is not one of the
gateway's flows.

**Cases.** See [How a case works](#how-a-case-works). With `case: order` the table keeps one position for each value of
the argument `order`. A call that lacks the argument (or whose value is not a text or a whole number of at most 200
characters) is refused. A result that carries no case changes nothing. Without `case`, the process has one instance for
the agent: this is what it means, not a gap, and after the process ended the tools it names are refused.

**BPMN XML.** A file that starts with `<` is read as BPMN 2.0 XML: the root `definitions` in BPMN's model namespace
with one `process`, the elements above, `incoming` and `outgoing` (checked against the flows), `conditionExpression`
(text; `xsi:type` is allowed) and the attributes `mas:case` (on the process) and `mas:role` (on a user task), the
namespace `urn:mas-lab:bpmn`. The parser is the standard library's `expat`, which expands nothing: any `DOCTYPE` is
refused (so no entity, internal or external, is declared, expanded or fetched), and the `BPMNDiagram` section, which
only says where the shapes are drawn and means nothing to a table, is the one thing skipped, by name. Any other
element or attribute is refused as it is in the mapping form.

Refused by name: any other element (`parallelGateway`, `inclusiveGateway`, `subProcess`, `scriptTask`, `boundaryEvent`,
`intermediateCatchEvent`, `callActivity`, `documentation`, `collaboration`, ...), any other attribute, a condition that
is not in the subset or reads a name other than `args`, a condition on a flow that does not leave a gateway, a gateway
flow with no condition that is not the default, conditions it cannot tell apart, a process with no end event, two start
events, a loop with no task in it, two user tasks in a row, user tasks that ask different roles, a call that two
different steps would take, a flow to a step that does not exist, a `DOCTYPE`, XML that is not well formed.

## What the kit checks

| Invariant | What it says |
|---|---|
| PI-01 | the importer declares its format, examples (each with the cases the tables must answer) and documents to refuse; none declared is a failure |
| PI-02 | what it writes is read by the runtime's loader and is well formed, total and inside its domains |
| PI-03 | every table keeps its properties on every reachable state, each stated in a sentence |
| PI-04 | every input of a table is named by a property |
| PI-05 | a table only vetoes the scheduler's `call`, `result` and `resolved`, within the answers they take, and the host's wiring accepts it |
| PI-06 | driven with the example's cases in order, the tables give the answers the example says |
| PI-07 | a document with a construct it does not understand is refused and the error names the construct |
| PI-08 | a key it does not know and an empty document are refused |
| PI-09 | the same document gives the same tables, and is left unchanged |
| PI-10 | it reads no environment variable and writes no file |

## How a case works

A "case" is one run of the process for one thing, named by an argument of the call. Say the workflow is "look the
order up, then pay it", and the document says `case: order_id`. Then the process is followed separately for each
value of `order_id`:

```
lookup_order(order_id=18)   allowed   (order 18 is now looked up)
pay(order_id=17)            refused   (order 17 was never looked up; order 18 does not count for it)
lookup_order(order_id=17)   allowed
pay(order_id=17)            allowed   (order 17 is looked up, so it may be paid)
```

Each value (`17`, `18`) is one case with its own state. A call with no `order_id` is refused, since nobody can say which
case it belongs to. Without `case`, the whole agent is one case: looking up any order would allow paying any order.

How it is kept: the state of a case is saved with the kernel's checkpoint under `<table>@<value>` (`refunds@17`), is
undone with the step that opened it, and is dropped once the case is back where it began (the process ended and
restarted, a refused call changed nothing). Only cases in progress count, at most 10,000 at once: a call that would
open one more is refused. An offer touches one case, however many are open.

## Limits

* **Who answers is as true as `operator_context`.** The table checks the role and identity the host put in the answer.
  It cannot tell whether the host got them from a real login. With no `assignee` or `role` declared there is no check
  (the duty takes any yes for the held call), and a policy that needs the check must declare the role.
* **A yes is bound to the held call's tool and arguments,** not to a hold id: the call that comes back for scheduling
  does not carry one. Two identical calls are one call to the table.
* **Counters count what a tool returns ok, by one argument.** Only the type `nat` and `add` of one argument of one
  tool are read. A field a result carries, a value held by the session or by another tool, time, place, purpose or the
  caller are not read; a constraint on a term of the vocabulary is refused by name, and a bare name that is not a
  declared counter reads an argument of that name, which a call that lacks it fails.
* **Conditions that cannot be decided are refused.** Overlap is decided for conjunctions of `args.x <op> constant`; an
  `or`, a call or a comparison of two arguments on the ways to one tool is refused rather than guessed.
* **One workflow per case.** With `case`, cases are independent and at most 10,000 are in progress at once; without it there is one.
* **Process shapes.** One process, no parallel or inclusive gateway, no sub-process, no timer or message: refused.
* **Strings and numbers.** A comparison between a text and a number matches nothing, so the call is refused.
* **Profile choices.** The importers use standard fields in a narrower or different sense: `implementation` names a tool
  (BPMN defines it as a technology), the ODRL `target` is a tool and a duty `assignee` is a role, and `mas:variables`,
  `mas:case` and `mas:role` are this importer's own keys. A document written for another reader may mean something else
  by them.
* **The meaning of the document.** The kit shows the tables equal their sentences and cases. Whether those are what
  the customer meant is a reading by a person.

## Vocabulary and licence

No vocabulary file, schema or specification text is shipped or copied. The names the importers read were checked
against the public specifications: ODRL Information Model 2.2 and ODRL Vocabulary & Expression 2.2 (W3C
Recommendations, under the W3C document licence), for the rule and policy keys, the constraint keys, the operators,
the logical operators, the policy types and `obtainConsent`; and the BPMN 2.0 model schema (OMG; the copy read carried
no licence header, the specification is OMG's) for the element names, the attributes (`implementation`, `default`,
`sourceRef`, `targetRef`, `conditionExpression`, `incoming`, `outgoing`) and the model namespace. The sentences of the
tables are written by the importers.

## Writing an importer

An importer is a class with `FORMAT`, `EXAMPLES` (documents with `cases`: `{"on": "dp_scheduler.call", "facts": {...},
"answer": "hold"}`, `""` meaning no table speaks), `UNSUPPORTED` (documents with the `construct` the error must name) and
`compile(document) -> list[mapping]` (the contract is `mas.runtime.contracts.policy_importer.PolicyImporter`; a mapping may add `case`, the argument that names the case). It raises `mas.runtime.contracts.policy_importer.Unsupported` for a construct it does not
understand. Register it in a `library.yaml` row of type `policy_importer`; the kit runs on it as on the two shipped.

## Later: no kernel line at all

Today the runtime has one generic line for this unit: a table's `params` (numbers such as the digest of a call or an
amount) are read from the fact `params` of an offer, which `ImportedPolicies` fills. The alternative is zero kernel
lines: the digest and the amount become plain *facts* of the call (`facts["digest"]`, `facts["args_amount"]`) and a
table reads them in a guard as it reads a state variable.

* For: the kernel does not know the word `params` for policies, and a hand-written table could use the same facts.
* For: one mechanism (facts) instead of two (facts and params).
* Against: guards today read only the state and the declared params, never facts, so the table language and its
  checker (totality, properties, the kit) must learn a second source of values: a larger change, in the part kept
  minimal on purpose.
* Against: a fact has no declared bound, so the bounded checker would need a declared type for each (`nat`, up to what).
* Against: today a table says in `params` what it needs from the host, which the kit can read; facts would hide that.

The one generic line is the cheaper way until the table language reads facts for another reason.
