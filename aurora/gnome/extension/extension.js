// Aurora's window of the desktop. On Wayland, ordinary programs can't see other
// windows, take screenshots without asking, or press keys; GNOME Shell can. This
// extension exposes a small D-Bus service (dev.aurora.Shell) for the Aurora assistant.
//
// Every method needs a token that is regenerated each time the extension starts and
// written to ~/.local/state/aurora/shell-token (mode 0600), so sandboxed apps (snap,
// flatpak), which can't read that file, can't use the service.

import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'dev.aurora.Shell';
const OBJECT_PATH = '/dev/aurora/Shell';
const VERSION = '1';

const IFACE = `
<node>
  <interface name="dev.aurora.Shell">
    <method name="Version"><arg type="s" direction="out" name="version"/></method>
    <method name="ScreenInfo">
      <arg type="s" direction="in" name="token"/><arg type="s" direction="out" name="json"/>
    </method>
    <method name="ListWindows">
      <arg type="s" direction="in" name="token"/><arg type="s" direction="out" name="json"/>
    </method>
    <method name="WindowAction">
      <arg type="s" direction="in" name="token"/><arg type="t" direction="in" name="id"/>
      <arg type="s" direction="in" name="action"/><arg type="i" direction="in" name="arg"/>
      <arg type="s" direction="out" name="result"/>
    </method>
    <method name="Screenshot">
      <arg type="s" direction="in" name="token"/><arg type="s" direction="in" name="what"/>
      <arg type="s" direction="in" name="path"/><arg type="b" direction="out" name="ok"/>
    </method>
    <method name="PressKeys">
      <arg type="s" direction="in" name="token"/><arg type="s" direction="in" name="combo"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
    <method name="TypeText">
      <arg type="s" direction="in" name="token"/><arg type="s" direction="in" name="text"/>
      <arg type="b" direction="out" name="ok"/>
    </method>
    <method name="Click">
      <arg type="s" direction="in" name="token"/><arg type="d" direction="in" name="x"/>
      <arg type="d" direction="in" name="y"/><arg type="u" direction="in" name="button"/>
      <arg type="u" direction="in" name="count"/><arg type="b" direction="out" name="ok"/>
    </method>
  </interface>
</node>`;

const MODIFIERS = {
    ctrl: Clutter.KEY_Control_L, control: Clutter.KEY_Control_L,
    alt: Clutter.KEY_Alt_L, shift: Clutter.KEY_Shift_L,
    super: Clutter.KEY_Super_L, win: Clutter.KEY_Super_L, meta: Clutter.KEY_Super_L,
};

const KEY_ALIASES = {
    enter: 'Return', return: 'Return', esc: 'Escape', escape: 'Escape', tab: 'Tab',
    space: 'space', backspace: 'BackSpace', delete: 'Delete', del: 'Delete', insert: 'Insert',
    up: 'Up', down: 'Down', left: 'Left', right: 'Right', home: 'Home', end: 'End',
    pageup: 'Page_Up', pagedown: 'Page_Down', print: 'Print', menu: 'Menu',
    plus: 'plus', minus: 'minus', comma: 'comma', period: 'period', slash: 'slash',
};

function keyvalFor(name) {
    const lower = name.toLowerCase();
    if (lower in MODIFIERS)
        return MODIFIERS[lower];
    if (/^f([1-9]|1[0-2])$/.test(lower))
        return Clutter[`KEY_${lower.toUpperCase()}`];
    if (lower in KEY_ALIASES)
        return Clutter[`KEY_${KEY_ALIASES[lower]}`];
    if ([...name].length === 1)
        return Clutter.unicode_to_keysym(lower.codePointAt(0));
    const direct = Clutter[`KEY_${name}`];
    if (direct === undefined)
        throw new Error(`Unknown key "${name}"`);
    return direct;
}

function now() {
    return GLib.get_monotonic_time();  // microseconds, what the virtual devices expect
}

export default class AuroraExtension extends Extension {
    enable() {
        this._token = GLib.uuid_string_random().replaceAll('-', '') +
            GLib.uuid_string_random().replaceAll('-', '');
        this._writeToken();
        // Create the virtual input devices once the shell has finished starting: events sent
        // right after a device is created can be lost, so don't create it on the first call.
        if (Main.layoutManager._startingUp) {
            this._startupId = Main.layoutManager.connect('startup-complete', () => {
                Main.layoutManager.disconnect(this._startupId);
                this._startupId = 0;
                this._device('keyboard');
                this._device('pointer');
            });
        } else {
            this._device('keyboard');
            this._device('pointer');
        }
        this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE, this);
        this._dbus.export(Gio.DBus.session, OBJECT_PATH);
        this._nameId = Gio.bus_own_name_on_connection(
            Gio.DBus.session, BUS_NAME, Gio.BusNameOwnerFlags.REPLACE, null, null);
    }

    disable() {
        if (this._startupId) {
            Main.layoutManager.disconnect(this._startupId);
            this._startupId = 0;
        }
        if (this._nameId)
            Gio.bus_unown_name(this._nameId);
        this._dbus?.unexport();
        this._dbus = null;
        this._nameId = 0;
        this._keyboard = null;
        this._pointer = null;
        this._token = null;
        try {
            Gio.File.new_for_path(this._tokenPath()).delete(null);
        } catch (e) {}
    }

    // Virtual input devices are made on first use: at login the seat may not be ready yet.
    _device(kind) {
        const key = kind === 'keyboard' ? '_keyboard' : '_pointer';
        if (!this[key]) {
            const seat = Clutter.get_default_backend().get_default_seat();
            this[key] = seat.create_virtual_device(kind === 'keyboard'
                ? Clutter.InputDeviceType.KEYBOARD_DEVICE : Clutter.InputDeviceType.POINTER_DEVICE);
        }
        return this[key];
    }

    // ----- token -----

    _tokenPath() {
        return GLib.build_filenamev([GLib.get_user_state_dir(), 'aurora', 'shell-token']);
    }

    _writeToken() {
        const path = this._tokenPath();
        GLib.mkdir_with_parents(GLib.path_get_dirname(path), 0o700);
        Gio.File.new_for_path(path).replace_contents(
            new TextEncoder().encode(this._token), null, false,
            Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
    }

    _check(token) {
        if (!this._token || token !== this._token)
            throw new Error('Access denied: wrong token');
    }

    // ----- D-Bus methods -----

    Version() {
        return VERSION;
    }

    ScreenInfo(token) {
        this._check(token);
        const wm = global.workspace_manager;
        return JSON.stringify({
            width: global.stage.width,
            height: global.stage.height,
            workspaces: wm.get_n_workspaces(),
            active_workspace: wm.get_active_workspace_index(),
        });
    }

    _windows() {
        return global.get_window_actors()
            .map(a => a.meta_window)
            .filter(w => w && !w.skip_taskbar &&
                [Meta.WindowType.NORMAL, Meta.WindowType.DIALOG,
                    Meta.WindowType.MODAL_DIALOG].includes(w.get_window_type()));
    }

    ListWindows(token) {
        this._check(token);
        const tracker = Shell.WindowTracker.get_default();
        const focus = global.display.focus_window;
        return JSON.stringify(this._windows().map(w => {
            const r = w.get_frame_rect();
            return {
                id: w.get_id(),
                title: w.get_title() ?? '',
                app: tracker.get_window_app(w)?.get_name() ?? '',
                wm_class: w.get_wm_class() ?? '',
                pid: w.get_pid(),
                workspace: w.is_on_all_workspaces() ? -1 : (w.get_workspace()?.index() ?? -1),
                focused: w === focus,
                minimized: w.minimized,
                maximized: w.get_maximized() === Meta.MaximizeFlags.BOTH,
                fullscreen: w.is_fullscreen(),
                x: r.x, y: r.y, width: r.width, height: r.height,
            };
        }));
    }

    WindowAction(token, id, action, arg) {
        this._check(token);
        const time = global.display.get_current_time_roundtrip();
        const wm = global.workspace_manager;
        if (action === 'switch_workspace') {
            const ws = wm.get_workspace_by_index(Math.max(0, Math.min(arg, wm.get_n_workspaces() - 1)));
            ws.activate(time);
            return `active ${wm.get_active_workspace_index()} of ${wm.get_n_workspaces()}`;
        }
        const win = this._windows().find(w => w.get_id() === id);
        if (!win)
            throw new Error(`No window with id ${id}`);
        switch (action) {
        case 'focus':
            Main.activateWindow(win, time);
            break;
        case 'close':
            win.delete(time);
            break;
        case 'minimize':
            win.minimize();
            break;
        case 'maximize':
            win.maximize(Meta.MaximizeFlags.BOTH);
            break;
        case 'unmaximize':
            win.unmaximize(Meta.MaximizeFlags.BOTH);
            break;
        case 'fullscreen':
            if (win.is_fullscreen())
                win.unmake_fullscreen();
            else
                win.make_fullscreen();
            break;
        case 'left_half':
        case 'right_half': {
            if (win.get_maximized())
                win.unmaximize(Meta.MaximizeFlags.BOTH);
            const area = win.get_work_area_current_monitor();
            const half = Math.floor(area.width / 2);
            const x = action === 'left_half' ? area.x : area.x + half;
            win.move_resize_frame(true, x, area.y, half, area.height);
            break;
        }
        case 'move_to_workspace': {
            const index = Math.max(0, Math.min(arg, wm.get_n_workspaces() - 1));
            win.change_workspace_by_index(index, false);
            break;
        }
        default:
            throw new Error(`Unknown action "${action}"`);
        }
        return 'ok';
    }

    async ScreenshotAsync([token, what, path], invocation) {
        try {
            this._check(token);
            const file = Gio.File.new_for_path(path);
            const stream = file.replace(null, false,
                Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, null);
            const shooter = new Shell.Screenshot();
            if (what === 'window')
                await shooter.screenshot_window(true, false, stream);
            else
                await shooter.screenshot(false, stream);
            stream.close(null);
            invocation.return_value(new GLib.Variant('(b)', [true]));
        } catch (e) {
            invocation.return_error_literal(Gio.DBusError, Gio.DBusError.FAILED, String(e.message ?? e));
        }
    }

    _tap(keyval, state) {
        this._device('keyboard').notify_keyval(now(), keyval, state);
    }

    PressKeys(token, combo) {
        this._check(token);
        const keys = combo.split('+').map(k => k.trim()).filter(k => k).map(keyvalFor);
        if (!keys.length)
            throw new Error('No keys given');
        for (const k of keys)
            this._tap(k, Clutter.KeyState.PRESSED);
        for (const k of keys.reverse())
            this._tap(k, Clutter.KeyState.RELEASED);
        return true;
    }

    TypeText(token, text) {
        this._check(token);
        if (text.length > 4000)
            throw new Error('Text too long (max 4000 characters)');
        for (const ch of text) {
            const keyval = ch === '\n' ? Clutter.KEY_Return
                : ch === '\t' ? Clutter.KEY_Tab
                    : Clutter.unicode_to_keysym(ch.codePointAt(0));
            this._tap(keyval, Clutter.KeyState.PRESSED);
            this._tap(keyval, Clutter.KeyState.RELEASED);
        }
        return true;
    }

    Click(token, x, y, button, count) {
        this._check(token);
        this._device('pointer').notify_absolute_motion(now(), x, y);
        for (let i = 0; i < Math.max(1, Math.min(count, 3)); i++) {
            this._device('pointer').notify_button(now(), button || Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
            this._device('pointer').notify_button(now(), button || Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
        }
        return true;
    }
}
