# _record_finished_fix

- module: CloudFactoryManager.manager (Nodes/CloudFactory)
- signature: CloudFactoryManager._record_finished_fix(agent_id, run) -> bool
- when: Cursor finished a merge-fix and neither the run nor the order named a pull. Cancel the VM, set the hash `status` to `finished`, and do not write `CLOUDFINISHED`. Returns true.
- replaces: nothing
