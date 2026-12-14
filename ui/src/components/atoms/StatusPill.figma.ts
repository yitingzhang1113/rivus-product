// url=https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus?node-id=TODO_STATUS_PILL_NODE_ID
// source=./StatusPill.jsx
// component=StatusPill
// TODO: Replace TODO_STATUS_PILL_NODE_ID with the node-id of the published StatusPill component.
import figma from 'figma'
const instance = figma.selectedInstance

const status = instance.getEnum('Status', {
  'Live': 'live',
  'Running': 'running',
  'Complete': 'complete',
  'Failed': 'failed',
  'Training': 'training',
  'In Progress': 'in_progress',
  'Evaluating': 'evaluating',
  'Queued': 'queued',
  'Paused': 'paused',
  'Draft': 'draft',
  'Archived': 'archived',
  'Accepted': 'accepted',
  'Rejected': 'rejected',
  'Staged': 'staged',
  'Paper': 'paper',
  'Deployed': 'deployed',
  'Dry-Run': 'dry-run',
  'Ready': 'ready',
  'Active': 'active',
  'Warning': 'warning',
  'Deprecated': 'deprecated',
  'Interrupted': 'interrupted',
})
const size = instance.getEnum('Size', {
  'Small': 'sm',
  'Medium': 'md',
  'Large': 'lg',
})
const showDot = instance.getBoolean('Show Dot')

export default {
  example: figma.code`<StatusPill status="${status}" size="${size}" dot={${showDot}} />`,
  imports: ['import { StatusPill } from "@/components/atoms"'],
  id: 'status-pill',
}
