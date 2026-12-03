import './RoundtableAppearancePicker.css'
import RobotAvatar from '../RobotAvatar'
import type { RobotAvatarState } from '../../utils/robotAvatarState'
import { avatarShapes, avatarColors, type MemberAppearance } from './roundtableAvatars'
export default function RoundtableShapeAvatar({ appearance, state = 'done' }: { appearance: MemberAppearance; state?: RobotAvatarState }) {
  const shape = avatarShapes.find(item => item.id === appearance.avatar_shape) ?? avatarShapes[0]
  const color = avatarColors.find(item => item.id === appearance.avatar_color) ?? avatarColors[0]
  return <RobotAvatar state={state} silhouette={shape.body} bodyColor={color.value} />
}
