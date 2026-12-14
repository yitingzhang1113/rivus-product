// url=https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus?node-id=TODO_CARD_NODE_ID
// source=./Card.jsx
// component=Card
// TODO: Replace TODO_CARD_NODE_ID with the node-id of the published Card component.
import figma from 'figma'
const instance = figma.selectedInstance

const variant = instance.getEnum('Variant', {
  'Default': 'default',
  'Warn': 'warn',
  'Red': 'red',
  'Accent': 'accent',
  'Ghost': 'ghost',
})
const padding = instance.getEnum('Padding', {
  'Small': 'sm',
  'Medium': 'md',
  'Large': 'lg',
  'None': 'none',
})
const content = instance.getSlot('Content')

export default {
  example: figma.code`<Card variant="${variant}" padding="${padding}">${content}</Card>`,
  imports: ['import { Card } from "@/components/atoms"'],
  id: 'card',
}
