// Message popup primitive: a message with an icon in the middle of the primary
// screen, styled like GNOME's own on-screen popups, e.g. for the volume. What it
// says and how long it stays up is up to the Python plugins.

import St from 'gi://St';
import GLib from 'gi://GLib';
import Clutter from 'gi://Clutter';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

// Gone by then even if nobody hides it, e.g. because EasySpeak quit meanwhile.
const LONGEST_MS = 60000;

export class MessagePopup {
    constructor() {
        this._box = null;
        this._timer = null;
    }

    show(iconName, text) {
        this.hide();
        const box = new St.BoxLayout({
            style_class: 'osd-window',
            style: 'spacing: 16px;',
            reactive: false,
        });
        box.add_child(new St.Icon({ icon_name: iconName, icon_size: 48 }));
        box.add_child(new St.Label({ text, y_align: Clutter.ActorAlign.CENTER }));
        Main.uiGroup.add_child(box);

        const monitor = Main.layoutManager.primaryMonitor;
        const [, width] = box.get_preferred_width(-1);
        const [, height] = box.get_preferred_height(width);
        box.set_position(
            monitor.x + Math.floor((monitor.width - width) / 2),
            monitor.y + Math.floor((monitor.height - height) / 2));
        this._box = box;
        this._timer = GLib.timeout_add(GLib.PRIORITY_DEFAULT, LONGEST_MS, () => {
            this._timer = null;
            this.hide();
            return GLib.SOURCE_REMOVE;
        });
    }

    hide() {
        if (this._timer) {
            GLib.source_remove(this._timer);
            this._timer = null;
        }
        this._box?.destroy();
        this._box = null;
    }
}
