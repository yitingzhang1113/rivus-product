// url=https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus?node-id=TODO_INPUT_NODE_ID
// source=./Input.jsx
// component=Input
// TODO: Replace TODO_INPUT_NODE_ID with the node-id of the published Input component.
import figma from 'figma'
const instance = figma.selectedInstance

const placeholder = instance.getString('Placeholder')
const size = instance.getEnum('Size', {
  'Small': 'sm',
  'Medium': 'md',
})
const mono = instance.getBoolean('Mono')
const disabled = instance.getBoolean('Disabled')

export default {
  example: figma.code`<Input placeholder="${placeholder}" size="${size}"${mono ? ' mono' : ''}${disabled ? ' disabled' : ''} onChange={() => {}} />`,
  imports: ['import { Input } from "@/components/atoms"'],
  id: 'input',
}
