// Cursor trail primitive: while on, leaves dots that fade where the pointer
// passes, so its movement is easy to follow. Whether and when it shows is up
// to the Python plugins.

import St from 'gi://St';
import GLib from 'gi://GLib';
import Clutter from 'gi://Clutter';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

const LOOK_MS = 16;
const FADE_MS = 500;
const DOT_SIZE = 14;
const DOT_SPACING = 6;
const DOT_OPACITY = 178;

export class CursorTrail {
    constructor() {
        this._timer = null;
        this._last = null;
        this._dots = new Set();
    }

    show() {
        if (this._timer) return;
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, LOOK_MS, () => {
            this._follow();
            return GLib.SOURCE_CONTINUE;
        });
    }

    hide() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = null;
        }
        const dots = [...this._dots];
        this._dots.clear();
        dots.forEach((dot) => dot.destroy());
        this._last = null;
    }

    _follow() {
        const [x, y] = global.get_pointer();
        if (this._last && Math.hypot(x - this._last[0], y - this._last[1]) < DOT_SPACING)
            return;
        this._last = [x, y];
        const dot = new St.Widget({
            reactive: false,
            x: x - DOT_SIZE / 2,
            y: y - DOT_SIZE / 2,
            width: DOT_SIZE,
            height: DOT_SIZE,
            opacity: DOT_OPACITY,
            style: `background-color: -st-accent-color; border-radius: ${DOT_SIZE / 2}px;`,
        });
        dot.set_pivot_point(0.5, 0.5);
        Main.uiGroup.add_child(dot);
        this._dots.add(dot);
        dot.ease({
            opacity: 0,
            scale_x: 0.3,
            scale_y: 0.3,
            duration: FADE_MS,
            mode: Clutter.AnimationMode.EASE_OUT_QUAD,
            onStopped: () => {
                if (this._dots.delete(dot)) dot.destroy();
            },
        });
    }
}
