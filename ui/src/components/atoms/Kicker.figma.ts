// url=https://www.figma.com/design/GxDKvxpmg4qIcnlcs3VnYZ/Rivus?node-id=TODO_KICKER_NODE_ID
// source=./Kicker.jsx
// component=Kicker
// TODO: Replace TODO_KICKER_NODE_ID with the node-id of the published Kicker component.
import figma from 'figma'
const instance = figma.selectedInstance

const label = instance.getString('Label')

export default {
  example: figma.code`<Kicker>${label}</Kicker>`,
  imports: ['import { Kicker } from "@/components/atoms"'],
  id: 'kicker',
}
