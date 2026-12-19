# Budget: state that travels between agents

A planner hands a slice of its token budget to a researcher. The slice is *carried state*: it comes from the planner's
rule table, travels in the message, and is taken by the researcher's rule table, never by the model.

- `budget.machine.yaml`: the table both agents run. It says what it carries (`slice`, a number up to 1000), when it
  sends it (`delegate`) and when it takes it (`granted`), and the property that no token is created or lost.
- `run.py`: the two agents over a signed, negotiated hop. The sides negotiate the names and the signing algorithm first,
  the packet is signed (an in-process HMAC key stands in for a deployment's), the researcher's inbox checks signature,
  identity, expiry, recipient and replay before its table sees the slice. Run it: `python docs/examples/budget/run.py`.
- Over A2A: set `carried_state: true` on the `a2a` link. The offer, fields and signature go in the message metadata under
  the extension's keys and `A2A-Extensions` activates it; `library-ioa/tests/test_a2a_carried_state.py` runs a real A2A
  HTTP server behind `carried_gate`.
- To check the team: declare the edge in the planner's `communication.peers`
  (`{id: researcher, link: {type: a2a, params: {carried_state: true}}, signing: {required: true, key: planner-signing}}`)
  and run `mas-ctl verify --run SPEC` (the tables are the ones the plugins of each agent ship). It reports CS-2, CS-4, CS-6 and CS-7 for each edge, then CS-1 to CS-8 for the
  contract, and lists what it does not prove.
