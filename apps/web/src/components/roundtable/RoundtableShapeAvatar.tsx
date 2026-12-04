import './RoundtableAppearancePicker.css'
import RobotAvatar from '../RobotAvatar'
import type { RobotAvatarState } from '../../utils/robotAvatarState'
import { avatarShapes, avatarColors, type MemberAppearance } from './roundtableAvatars'
export default function RoundtableShapeAvatar({ appearance, state = 'done', ambient = false, motionSeed }: { appearance: MemberAppearance; state?: RobotAvatarState; ambient?: boolean; motionSeed?: string }) {
  const shape = avatarShapes.find(item => item.id === appearance.avatar_shape) ?? avatarShapes[0]
  const color = avatarColors.find(item => item.id === appearance.avatar_color) ?? avatarColors[0]
  return <RobotAvatar state={state} ambient={ambient} motionSeed={motionSeed} silhouette={shape.body} bodyColor={color.value} />
}
