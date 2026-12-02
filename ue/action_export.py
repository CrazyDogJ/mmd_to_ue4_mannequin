import math
import os
from pathlib import PureWindowsPath

import bpy
from bpy.props import StringProperty
from bpy_extras.io_utils import ExportHelper


def action_curves(animation):
    action = animation.action
    if not hasattr(action, "slots"):
        yield from action.fcurves
        return

    slot = animation.action_slot
    if slot:
        for layer in action.layers:
            for strip in layer.strips:
                if strip.type == 'KEYFRAME':
                    bag = strip.channelbag(slot)
                    if bag:
                        yield from bag.fcurves


def keyed_frame_range(animation):
    ranges = [
        curve.range() for curve in action_curves(animation)
        if not curve.mute and not (curve.group and curve.group.mute)
        and (curve.keyframe_points or curve.sampled_points)
    ]
    if not ranges:
        return None
    start = math.floor(min(bounds[0] for bounds in ranges))
    end = math.ceil(max(bounds[1] for bounds in ranges))
    # Give a single keyed pose one frame of playback in Unreal.
    return start, max(end, start + 1)


def export_action(context, rig, filepath, start, end):
    animation = rig.animation_data
    action = animation.action
    slot = getattr(animation, "action_slot", None)
    tracks = animation.nla_tracks
    active_track = tracks.active
    track_states = [(track, track.mute, track.is_solo, track.select) for track in tracks]
    use_nla = animation.use_nla
    pose_position = rig.data.pose_position
    scene = context.scene
    frame, subframe = scene.frame_current, scene.frame_subframe
    mode = rig.mode
    export_track = None

    try:
        if pose_position != 'POSE':
            rig.data.pose_position = 'POSE'
        for track, muted, solo, _selected in track_states:
            if solo:
                track.is_solo = False
            if not muted:
                track.mute = True
        animation.use_nla = True
        animation.action = None
        export_track = tracks.new()
        # Blender's FBX sampler can omit the last key when sampling across zero.
        # Rebase negative source ranges on the strip before baking the take.
        strip_start = max(0, start)
        strip = export_track.strips.new(action.name, strip_start, action)
        if slot:
            strip.action_slot = slot
        strip.action_frame_start = min(start, strip.action_frame_start)
        strip.action_frame_end = end
        strip.action_frame_start = start
        strip.frame_start_raw = strip_start
        strip.frame_end_raw = strip_start + (end - start)
        scene.frame_set(strip_start)
        with context.temp_override(selected_objects=[rig]):
            return bpy.ops.export_scene.fbx(
                filepath=filepath,
                use_selection=True,
                object_types={'ARMATURE'},
                apply_scale_options='FBX_SCALE_UNITS',
                add_leaf_bones=False,
                use_armature_deform_only=False,
                bake_anim=True,
                bake_anim_use_all_actions=False,
                bake_anim_use_nla_strips=True,
                bake_anim_use_all_bones=True,
                bake_anim_force_startend_keying=True,
                bake_anim_step=1.0,
                bake_anim_simplify_factor=0.0,
            )
    finally:
        if export_track:
            tracks.remove(export_track)
        animation.action = action
        if slot:
            animation.action_slot = slot
        tracks.active = active_track
        for track, muted, solo, selected in track_states:
            if track.mute != muted:
                track.mute = muted
            if track.is_solo != solo:
                track.is_solo = solo
            if track.select != selected:
                track.select = selected
        animation.use_nla = use_nla
        if rig.data.pose_position != pose_position:
            rig.data.pose_position = pose_position
        scene.frame_set(frame, subframe=subframe)
        if rig.mode != mode:
            bpy.ops.object.mode_set(mode=mode)


class CDUE4_OT_export_current_action(bpy.types.Operator, ExportHelper):
    bl_idname = "cd_ue4_functions.export_current_action"
    bl_label = "Export Current Action FBX"
    bl_description = "Export the active armature and its current Action over its keyed frame range"
    filename_ext = ".fbx"
    filter_glob: StringProperty(default="*.fbx", options={'HIDDEN'})

    @classmethod
    def poll(cls, context):
        rig = context.active_object
        if not rig or rig.type != 'ARMATURE' or rig.mode not in {'OBJECT', 'POSE'}:
            cls.poll_message_set("Select an armature in Object or Pose Mode")
            return False
        animation = rig.animation_data
        if not animation or not animation.action:
            cls.poll_message_set("Assign an Action to the active armature")
            return False
        if animation.use_tweak_mode:
            cls.poll_message_set("Exit NLA Tweak Mode before exporting the Action")
            return False
        return True

    def invoke(self, context, event):
        action = context.active_object.animation_data.action
        self._source = (context.active_object.as_pointer(), action.as_pointer(),
                        getattr(context.active_object.animation_data, "action_slot_handle", 0))
        directory = os.path.dirname(self.filepath or bpy.data.filepath)
        name = bpy.path.clean_name(action.name)
        if PureWindowsPath(name).is_reserved():
            name = "_" + name
        self.filepath = os.path.join(directory, name + self.filename_ext)
        return ExportHelper.invoke(self, context, event)

    def execute(self, context):
        if not self.poll(context):
            self.report({'ERROR'}, "Select an armature with an active Action outside NLA Tweak Mode")
            return {'CANCELLED'}
        rig = context.active_object
        animation = rig.animation_data
        source = (rig.as_pointer(), animation.action.as_pointer(), getattr(animation, "action_slot_handle", 0))
        if source != getattr(self, "_source", source):
            self.report({'ERROR'}, "The active armature or Action changed. Open the export dialog again")
            return {'CANCELLED'}
        bounds = keyed_frame_range(animation)
        if bounds is None:
            self.report({'ERROR'}, "The active Action has no keyed or sampled curves for this armature")
            return {'CANCELLED'}
        if not self.filepath:
            self.report({'ERROR'}, "Choose an FBX file path")
            return {'CANCELLED'}
        start, end = bounds
        name = animation.action.name
        try:
            result = export_action(context, rig, bpy.path.abspath(self.filepath), start, end)
        except (OSError, RuntimeError, TypeError, ValueError) as error:
            self.report({'ERROR'}, f"Could not export {name}: {error}")
            return {'CANCELLED'}
        if 'FINISHED' in result:
            self.report({'INFO'}, f"Exported {name} (frames {start} to {end})")
        return result
