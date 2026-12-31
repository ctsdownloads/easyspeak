// EasySpeak GNOME Shell extension preferences (gjs / GTK4 / libadwaita).
//
// Backs the "Settings" button the GNOME Extensions app shows for any extension
// that ships a prefs.js. It toggles whether EasySpeak starts at login, by
// writing the per-user autostart entry, opens the settings windows of the
// plugins the daemon offers, and opens an About dialog. The pure
// autostart text handling lives in extension-helpers.js so it can be unit-tested;
// this file is the Gio/Adw glue, which only runs inside the prefs process.

import Adw from 'gi://Adw';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Gtk from 'gi://Gtk';
import { ExtensionPreferences } from 'resource:///org/gnome/Shell/Extensions/js/extensions/prefs.js';

import {
    setAutostartEnabledInText,
    autostartEnabledFromText,
    pickAutostartSource,
    settingsPagesFromText,
} from './extension-helpers.js';

// Shared with the daemon (core.control) and the panel indicator: the daemon
// lists the plugins' settings windows in one file and takes commands from the
// other.
const CACHE_DIR = GLib.build_filenamev([GLib.get_home_dir(), '.cache', 'easyspeak']);
const SETTINGS_PAGES = GLib.build_filenamev([CACHE_DIR, 'settings-pages.json']);
const CONTROL_FILE = GLib.build_filenamev([CACHE_DIR, 'control']);

// ~/.config/autostart/easyspeak.desktop, matching core.desktop_integration.
const AUTOSTART_SUBPATH = ['autostart', 'easyspeak.desktop'];

// Last-resort content, used only when no autostart entry is installed anywhere,
// e.g. a pip install that never ran `easyspeak --configure autostart` and
// isn't a deb/rpm with the /etc/xdg copy. The enabled flag is added by
// setAutostartEnabledInText; the canonical richer entry lives in
// data/easyspeak-autostart.desktop, which this never duplicates.
const MINIMAL_AUTOSTART =
    '[Desktop Entry]\nType=Application\nName=EasySpeak\nExec=easyspeak\n';

const ABOUT = {
    application_name: 'EasySpeak',
    application_icon: 'audio-input-microphone',
    developer_name: 'Matt Hartley',
    comments:
        'Voice control for Linux desktops. Fully local, no cloud, Wayland-native.',
    website: 'https://easyspeak.dev/',
    issue_url: 'https://github.com/ctsdownloads/easyspeak/issues',
    copyright: '© Matt Hartley and the EasySpeak contributors',
};

// The models EasySpeak ships or fetches, under their own licenses; the same
// list as core/about.py, which the daemon's About dialog shows.
const LICENSE_URLS = {
    'CC-BY-4.0': 'https://creativecommons.org/licenses/by/4.0/',
    'CC-BY-SA-4.0': 'https://creativecommons.org/licenses/by-sa/4.0/',
    'CC0-1.0': 'https://creativecommons.org/publicdomain/zero/1.0/',
};
const LEGAL = [
    ['Parakeet TDT 0.6b v3 speech model', '© NVIDIA Corporation', 'CC-BY-4.0'],
    ['Whisper speech models', '© OpenAI, converted to CTranslate2 by SYSTRAN', 'MIT'],
    ['Hey Jarvis wake-word model (openWakeWord)', '© David Scripka', 'Apache-2.0'],
    ['Piper voice en_US-amy', '© Mycroft AI (Mimic 3 voices)', 'CC-BY-SA-4.0'],
    ['Piper voice de_DE-thorsten', '© Thorsten Müller', 'CC0-1.0'],
    ['Piper voice it_IT-paola', '© Paola Persico', 'CC0-1.0'],
    ['Piper voice fr_FR-siwis', '© SIWIS, University of Edinburgh', 'CC-BY-4.0'],
    ['Piper voice es_ES-davefx', '© davefx (OHF voice datasets)', 'CC0-1.0'],
];

export default class EasySpeakPreferences extends ExtensionPreferences {
    fillPreferencesWindow(window) {
        const page = new Adw.PreferencesPage();
        const group = new Adw.PreferencesGroup({ title: 'Configure EasySpeak' });
        page.add(group);

        const autostart = new Adw.SwitchRow({
            title: 'Start EasySpeak on login',
            subtitle: 'Launch EasySpeak automatically when you log in',
            active: this._autostartEnabled(),
        });
        autostart.connect('notify::active', (row) =>
            this._setAutostartEnabled(row.active));
        group.add(autostart);

        // Persisted in dconf via the extension's GSettings schema, and read by
        // extension.js to decide between the tray icon and the Quick Settings
        // toggle. Bound both ways so a change here takes effect live in the shell.
        const quickSettings = new Adw.SwitchRow({
            title: 'Show EasySpeak in Quick Settings Menu',
            subtitle:
                'Use a Quick Settings toggle instead of the panel tray icon',
            active: false,
        });
        this.getSettings().bind(
            'show-in-quick-settings', quickSettings, 'active',
            Gio.SettingsBindFlags.DEFAULT);
        group.add(quickSettings);

        const pages = settingsPagesFromText(
            this._readText(Gio.File.new_for_path(SETTINGS_PAGES)) ?? '');
        for (const { label, command } of pages) {
            const row = new Adw.ActionRow({ title: label, activatable: true });
            row.add_suffix(new Gtk.Image({ icon_name: 'go-next-symbolic' }));
            row.connect('activated', () => this._sendCommand(command));
            group.add(row);
        }

        const aboutGroup = new Adw.PreferencesGroup();
        page.add(aboutGroup);

        const about = new Adw.ActionRow({
            title: 'About EasySpeak',
            activatable: true,
        });
        about.add_suffix(new Gtk.Image({ icon_name: 'go-next-symbolic' }));
        about.connect('activated', () => this._presentAbout(window));
        aboutGroup.add(about);

        window.add(page);
    }

    _autostartFile() {
        return Gio.File.new_for_path(
            GLib.build_filenamev([GLib.get_user_config_dir(), ...AUTOSTART_SUBPATH]));
    }

    _autostartEnabled() {
        const file = this._autostartFile();
        if (!file.query_exists(null))
            return true;
        const [ok, contents] = file.load_contents(null);
        return ok ? autostartEnabledFromText(new TextDecoder().decode(contents)) : true;
    }

    // Text of a .desktop file, or null when it's absent or unreadable.
    _readText(file) {
        if (!file.query_exists(null))
            return null;
        const [ok, contents] = file.load_contents(null);
        return ok ? new TextDecoder().decode(contents) : null;
    }

    // The content the per-user override is built from: the user's own entry, the
    // packaged system entries, or a minimal last resort. pickAutostartSource
    // decides; this only reads the candidate files.
    _autostartSourceText() {
        const userText = this._readText(this._autostartFile());
        const systemTexts = GLib.get_system_config_dirs().map((dir) =>
            this._readText(Gio.File.new_for_path(
                GLib.build_filenamev([dir, ...AUTOSTART_SUBPATH]))));
        return pickAutostartSource(userText, systemTexts, MINIMAL_AUTOSTART);
    }

    _setAutostartEnabled(enabled) {
        const file = this._autostartFile();
        const dir = file.get_parent();
        if (!dir.query_exists(null))
            dir.make_directory_with_parents(null);
        const text = setAutostartEnabledInText(this._autostartSourceText(), enabled);
        const data = new TextEncoder().encode(text);
        file.replace_contents(
            data, null, false, Gio.FileCreateFlags.REPLACE_DESTINATION, null);
    }

    // The daemon picks the command up within a moment, if it's running.
    _sendCommand(command) {
        try {
            GLib.mkdir_with_parents(CACHE_DIR, 0o755);
            GLib.file_set_contents(CONTROL_FILE, command);
        } catch (e) {
            console.warn(`EasySpeak: failed to write control command: ${e.message}`);
        }
    }

    _presentAbout(window) {
        const dialog = new Adw.AboutDialog({
            ...ABOUT,
            license_type: Gtk.License.GPL_3_0,
        });
        dialog.add_link('Source Code', 'https://github.com/ctsdownloads/easyspeak');
        dialog.add_link(
            'Discussions', 'https://github.com/ctsdownloads/easyspeak/discussions');
        const known = { MIT: Gtk.License.MIT_X11, 'Apache-2.0': Gtk.License.APACHE_2_0 };
        for (const [title, owner, license] of LEGAL) {
            if (license in known)
                dialog.add_legal_section(title, owner, known[license], null);
            else
                dialog.add_legal_section(title, owner, Gtk.License.CUSTOM,
                    `<a href="${LICENSE_URLS[license]}">${license}</a>`);
        }
        dialog.present(window);
    }
}
