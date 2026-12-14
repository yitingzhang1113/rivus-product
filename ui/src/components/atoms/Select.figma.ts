// url=https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus?node-id=TODO_SELECT_NODE_ID
// source=./Select.jsx
// component=Select
// TODO: Replace TODO_SELECT_NODE_ID with the node-id of the published Select component.
import figma from 'figma'
const instance = figma.selectedInstance

const size = instance.getEnum('Size', {
  'Small': 'sm',
  'Medium': 'md',
})
const disabled = instance.getBoolean('Disabled')
const selectedLabel = instance.getString('Selected Option')

export default {
  example: figma.code`<Select size="${size}"${disabled ? ' disabled' : ''} onChange={() => {}}>
  <option>${selectedLabel}</option>
</Select>`,
  imports: ['import { Select } from "@/components/atoms"'],
  id: 'select',
}
