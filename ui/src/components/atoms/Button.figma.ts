// url=https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus?node-id=TODO_BUTTON_NODE_ID
// source=./Button.jsx
// component=Button
// TODO: Replace TODO_BUTTON_NODE_ID with the node-id of the published Button component.
//       Run get_code_connect_suggestions on the Figma file to discover it.
import figma from 'figma'
const instance = figma.selectedInstance

const variant = instance.getEnum('Variant', {
  'Primary': 'primary',
  'Default': 'default',
  'Ghost': 'ghost',
})
const size = instance.getEnum('Size', {
  'Small': 'sm',
  'Medium': 'md',
  'Large': 'lg',
  'XLarge': 'xl',
})
const disabled = instance.getBoolean('Disabled')
const label = instance.getString('Label')

export default {
  example: figma.code`<Button variant="${variant}" size="${size}" ${disabled ? 'disabled' : ''}>${label}</Button>`,
  imports: ['import { Button } from "@/components/atoms"'],
  id: 'button',
}
