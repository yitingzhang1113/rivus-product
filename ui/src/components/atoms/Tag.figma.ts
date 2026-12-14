// url=https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus?node-id=TODO_TAG_NODE_ID
// source=./Tag.jsx
// component=Tag
// TODO: Replace TODO_TAG_NODE_ID with the node-id of the published Tag component.
import figma from 'figma'
const instance = figma.selectedInstance

const color = instance.getEnum('Color', {
  'Default': 'default',
  'Accent': 'accent',
  'Amber': 'amber',
  'Red': 'red',
})
const label = instance.getString('Label')
const removable = instance.getBoolean('Removable')

export default {
  example: figma.code`<Tag color="${color}"${removable ? ' onRemove={() => {}}' : ''}>${label}</Tag>`,
  imports: ['import { Tag } from "@/components/atoms"'],
  id: 'tag',
}
