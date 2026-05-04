#include <furi.h>
#include <gui/gui.h>
#include <input/input.h>
#include <notification/notification.h>
#include <notification/notification_messages.h>
#include <rpc/rpc_app.h>

#define MUSIC_REMOTE_TEXT_SIZE   96
#define MUSIC_REMOTE_PACKET_SIZE 256
#define MUSIC_REMOTE_COVER_ID_SIZE 24
#define MUSIC_REMOTE_COVER_WIDTH 32
#define MUSIC_REMOTE_COVER_HEIGHT 32
#define MUSIC_REMOTE_COVER_BYTES ((MUSIC_REMOTE_COVER_WIDTH * MUSIC_REMOTE_COVER_HEIGHT) / 8)

typedef struct {
    FuriMessageQueue* input_queue;
    FuriMutex* mutex;
    Gui* gui;
    NotificationApp* notification;
    ViewPort* view_port;
    RpcAppSystem* rpc;
    bool running;
    bool shutting_down;
    bool connected;
    bool playing;
    uint32_t position;
    uint32_t duration;
    bool cover_ready;
    uint16_t cover_bytes_received;
    uint16_t cover_expected_bytes;
    char cover_id[MUSIC_REMOTE_COVER_ID_SIZE];
    uint8_t cover_bitmap[MUSIC_REMOTE_COVER_BYTES];
    char status[MUSIC_REMOTE_TEXT_SIZE];
    char source[16];
    char track[MUSIC_REMOTE_TEXT_SIZE];
    char artist[MUSIC_REMOTE_TEXT_SIZE];
    char album[MUSIC_REMOTE_TEXT_SIZE];
} MusicRemoteApp;

static const uint8_t music_remote_note_icon_16x16[] = {
    0x00, 0x00, 0x00, 0x1E, 0x80, 0x1F, 0x80, 0x11, 0x80, 0x11, 0x80,
    0x11, 0x80, 0x11, 0x80, 0x11, 0x80, 0x71, 0x80, 0xF9, 0x80, 0xF9,
    0x80, 0x71, 0x00, 0x00, 0x00, 0x38, 0x00, 0x7C, 0x00, 0x38, 0x00,
};

static const uint8_t music_remote_prev_icon_13x13[] = {
    0x04, 0x04, 0x0C, 0x04, 0x1C, 0x04, 0x3C, 0x04, 0x7C, 0x04, 0xFC, 0x04, 0xFC,
    0x04, 0x7C, 0x04, 0x3C, 0x04, 0x1C, 0x04, 0x0C, 0x04, 0x04, 0x04, 0x00, 0x00,
};

static const uint8_t music_remote_next_icon_13x13[] = {
    0x20, 0x04, 0x30, 0x04, 0x38, 0x04, 0x3C, 0x04, 0x3E, 0x04, 0x3F, 0x04, 0x3F,
    0x04, 0x3E, 0x04, 0x3C, 0x04, 0x38, 0x04, 0x30, 0x04, 0x20, 0x04, 0x00, 0x00,
};

static const uint8_t music_remote_play_icon_13x13[] = {
    0x02, 0x00, 0x06, 0x00, 0x0E, 0x00, 0x1E, 0x00, 0x3E, 0x00, 0x7E, 0x00, 0xFE,
    0x00, 0x7E, 0x00, 0x3E, 0x00, 0x1E, 0x00, 0x0E, 0x00, 0x06, 0x00, 0x02, 0x00,
};

static const uint8_t music_remote_pause_icon_13x13[] = {
    0x00, 0x00, 0x36, 0x00, 0x36, 0x00, 0x36, 0x00, 0x36, 0x00, 0x36, 0x00, 0x36,
    0x00, 0x36, 0x00, 0x36, 0x00, 0x36, 0x00, 0x36, 0x00, 0x36, 0x00, 0x00, 0x00,
};

static void music_remote_copy_clean(char* dst, size_t dst_size, const char* src) {
    size_t index = 0;
    for(const char* cursor = src; *cursor && index < dst_size - 1; cursor++) {
        char c = *cursor;
        dst[index++] = (c >= ' ' && c <= '~') ? c : '?';
    }
    dst[index] = '\0';
}

static char* music_remote_next_field(char** cursor) {
    char* start = *cursor;
    char* separator = strchr(start, '|');
    if(separator) {
        *separator = '\0';
        *cursor = separator + 1;
    } else {
        *cursor = start + strlen(start);
    }
    return start;
}

static uint32_t music_remote_parse_u32(const char* text) {
    uint32_t value = 0;
    while(*text >= '0' && *text <= '9') {
        value = (value * 10U) + (uint32_t)(*text - '0');
        text++;
    }
    return value;
}

static int8_t music_remote_parse_hex_nibble(char c) {
    if(c >= '0' && c <= '9') return c - '0';
    if(c >= 'a' && c <= 'f') return c - 'a' + 10;
    if(c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static void music_remote_send_packet(MusicRemoteApp* app, const char* type, const char* text) {
    if(!app->rpc || app->shutting_down) return;

    char packet[MUSIC_REMOTE_PACKET_SIZE];
    snprintf(packet, sizeof(packet), "%s||%s", type, text ? text : "");
    rpc_system_app_exchange_data(app->rpc, (const uint8_t*)packet, strlen(packet));
}

static void music_remote_set_status(MusicRemoteApp* app, const char* status) {
    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    music_remote_copy_clean(app->status, sizeof(app->status), status ? status : "");
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
}

static void music_remote_handle_state(MusicRemoteApp* app, char* payload) {
    char* cursor = payload;
    char* playing = music_remote_next_field(&cursor);
    char* track = music_remote_next_field(&cursor);
    char* artist = music_remote_next_field(&cursor);
    char* album = music_remote_next_field(&cursor);
    char* position = music_remote_next_field(&cursor);
    char* duration = music_remote_next_field(&cursor);
    music_remote_next_field(&cursor);
    music_remote_next_field(&cursor);
    char* source = cursor;

    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    const bool track_changed =
        strcmp(app->track, track) != 0 ||
        strcmp(app->artist, artist) != 0 ||
        strcmp(app->album, album) != 0 ||
        strcmp(app->source, source) != 0;
    app->connected = true;
    app->playing = strcmp(playing, "1") == 0;
    app->position = music_remote_parse_u32(position);
    app->duration = music_remote_parse_u32(duration);
    music_remote_copy_clean(app->track, sizeof(app->track), track);
    music_remote_copy_clean(app->artist, sizeof(app->artist), artist);
    music_remote_copy_clean(app->album, sizeof(app->album), album);
    music_remote_copy_clean(app->source, sizeof(app->source), source);
    app->status[0] = '\0';
    if(track_changed) {
        app->cover_ready = false;
        app->cover_bytes_received = 0;
        app->cover_expected_bytes = 0;
        app->cover_id[0] = '\0';
        memset(app->cover_bitmap, 0, sizeof(app->cover_bitmap));
    }
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
}

static void music_remote_handle_cover_begin(MusicRemoteApp* app, char* payload) {
    char* cursor = payload;
    char* cover_id = music_remote_next_field(&cursor);
    char* width = music_remote_next_field(&cursor);
    char* height = music_remote_next_field(&cursor);
    char* byte_count = cursor;
    const uint32_t parsed_width = music_remote_parse_u32(width);
    const uint32_t parsed_height = music_remote_parse_u32(height);
    const uint32_t parsed_byte_count = music_remote_parse_u32(byte_count);

    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    app->cover_ready = false;
    app->cover_bytes_received = 0;
    app->cover_expected_bytes = 0;
    app->cover_id[0] = '\0';
    memset(app->cover_bitmap, 0, sizeof(app->cover_bitmap));

    if(parsed_width == MUSIC_REMOTE_COVER_WIDTH &&
       parsed_height == MUSIC_REMOTE_COVER_HEIGHT &&
       parsed_byte_count == MUSIC_REMOTE_COVER_BYTES) {
        music_remote_copy_clean(app->cover_id, sizeof(app->cover_id), cover_id);
        app->cover_expected_bytes = MUSIC_REMOTE_COVER_BYTES;
    }
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
}

static void music_remote_handle_cover_chunk(MusicRemoteApp* app, char* payload) {
    char* cursor = payload;
    char* cover_id = music_remote_next_field(&cursor);
    char* offset_text = music_remote_next_field(&cursor);
    char* hex = cursor;
    const uint32_t offset = music_remote_parse_u32(offset_text);

    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    if(app->cover_expected_bytes == MUSIC_REMOTE_COVER_BYTES &&
       strcmp(app->cover_id, cover_id) == 0 &&
       offset < MUSIC_REMOTE_COVER_BYTES) {
        uint32_t write_offset = offset;
        while(hex[0] && hex[1] && write_offset < MUSIC_REMOTE_COVER_BYTES) {
            const int8_t high = music_remote_parse_hex_nibble(hex[0]);
            const int8_t low = music_remote_parse_hex_nibble(hex[1]);
            if(high < 0 || low < 0) break;
            app->cover_bitmap[write_offset++] = (uint8_t)((high << 4) | low);
            hex += 2;
        }
        if(write_offset > app->cover_bytes_received) {
            app->cover_bytes_received = write_offset;
        }
    }
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
}

static void music_remote_handle_cover_end(MusicRemoteApp* app, char* payload) {
    char* cover_id = payload;

    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    app->cover_ready =
        app->cover_expected_bytes == MUSIC_REMOTE_COVER_BYTES &&
        app->cover_bytes_received >= app->cover_expected_bytes &&
        strcmp(app->cover_id, cover_id) == 0;
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);
}

static void music_remote_handle_packet(MusicRemoteApp* app, const char* packet) {
    if(app->shutting_down) return;

    char buffer[MUSIC_REMOTE_PACKET_SIZE];
    strlcpy(buffer, packet, sizeof(buffer));
    char* cursor = buffer;
    char* type = music_remote_next_field(&cursor);
    music_remote_next_field(&cursor);
    char* text = cursor;

    if(strcmp(type, "STATE") == 0) {
        music_remote_handle_state(app, text);
    } else if(strcmp(type, "COVER_BEGIN") == 0) {
        music_remote_handle_cover_begin(app, text);
    } else if(strcmp(type, "COVER_CHUNK") == 0) {
        music_remote_handle_cover_chunk(app, text);
    } else if(strcmp(type, "COVER_END") == 0) {
        music_remote_handle_cover_end(app, text);
    } else if(strcmp(type, "STATUS") == 0) {
        music_remote_set_status(app, text);
    } else if(strcmp(type, "ERROR") == 0) {
        music_remote_set_status(app, text[0] ? text : "Music bridge error");
        notification_message(app->notification, &sequence_error);
    }

    view_port_update(app->view_port);
}

static void music_remote_copy_fit(
    Canvas* canvas,
    char* dst,
    size_t dst_size,
    const char* src,
    uint8_t max_width) {
    size_t width = 0;
    size_t index = 0;
    for(const char* cursor = src; *cursor && index < dst_size - 1; cursor++) {
        if(*cursor < ' ' || *cursor > '~') continue;
        const uint8_t glyph_width = canvas_glyph_width(canvas, *cursor);
        if(width + glyph_width > max_width) break;
        dst[index++] = *cursor;
        width += glyph_width;
    }
    dst[index] = '\0';
}

static void music_remote_draw_progress(Canvas* canvas, uint32_t position, uint32_t duration) {
    const uint8_t x = 3;
    const uint8_t y = 43;
    const uint8_t width = 122;
    canvas_draw_line(canvas, x, y, x + width, y);
    if(duration == 0) return;
    if(position > duration) position = duration;
    const uint8_t fill = (position * width) / duration;
    canvas_draw_line(canvas, x, y - 1, x + fill, y - 1);
    canvas_draw_line(canvas, x, y + 1, x + fill, y + 1);
}

static void music_remote_draw_album(Canvas* canvas, const uint8_t* cover_bitmap, bool cover_ready) {
    canvas_draw_frame(canvas, 3, 4, 34, 34);
    if(cover_ready) {
        canvas_draw_xbm(canvas, 4, 5, MUSIC_REMOTE_COVER_WIDTH, MUSIC_REMOTE_COVER_HEIGHT, cover_bitmap);
    } else {
        canvas_draw_xbm(canvas, 12, 12, 16, 16, music_remote_note_icon_16x16);
    }
}

static void music_remote_draw_callback(Canvas* canvas, void* context) {
    MusicRemoteApp* app = context;
    bool connected;
    bool playing;
    uint32_t position;
    uint32_t duration;
    bool cover_ready;
    uint8_t cover_bitmap[MUSIC_REMOTE_COVER_BYTES];
    char status[MUSIC_REMOTE_TEXT_SIZE];
    char track[MUSIC_REMOTE_TEXT_SIZE];
    char artist[MUSIC_REMOTE_TEXT_SIZE];
    char album[MUSIC_REMOTE_TEXT_SIZE];

    furi_check(furi_mutex_acquire(app->mutex, FuriWaitForever) == FuriStatusOk);
    connected = app->connected;
    playing = app->playing;
    position = app->position;
    duration = app->duration;
    cover_ready = app->cover_ready;
    memcpy(cover_bitmap, app->cover_bitmap, sizeof(cover_bitmap));
    strlcpy(status, app->status, sizeof(status));
    strlcpy(track, app->track, sizeof(track));
    strlcpy(artist, app->artist, sizeof(artist));
    strlcpy(album, app->album, sizeof(album));
    furi_check(furi_mutex_release(app->mutex) == FuriStatusOk);

    canvas_clear(canvas);
    canvas_set_color(canvas, ColorBlack);
    music_remote_draw_album(canvas, cover_bitmap, cover_ready);

    canvas_set_font(canvas, FontSecondary);
    char line[32];
    music_remote_copy_fit(canvas, line, sizeof(line), connected ? album : "Music Remote", 86);
    canvas_draw_str(canvas, 42, 11, line);

    canvas_set_font(canvas, FontPrimary);
    music_remote_copy_fit(canvas, line, sizeof(line), connected ? track : "Waiting", 84);
    canvas_draw_str(canvas, 42, 24, line);

    canvas_set_font(canvas, FontSecondary);
    const char* third = status[0] ? status : (connected ? artist : "Open Spotify or Music");
    music_remote_copy_fit(canvas, line, sizeof(line), third, 86);
    canvas_draw_str(canvas, 42, 36, line);

    music_remote_draw_progress(canvas, position, duration);

    canvas_draw_xbm(canvas, 28, 49, 13, 13, music_remote_next_icon_13x13);
    canvas_draw_xbm(
        canvas,
        58,
        49,
        13,
        13,
        playing ? music_remote_pause_icon_13x13 : music_remote_play_icon_13x13);
    canvas_draw_xbm(canvas, 88, 49, 13, 13, music_remote_prev_icon_13x13);

}

static void music_remote_input_callback(InputEvent* input_event, void* context) {
    MusicRemoteApp* app = context;
    furi_message_queue_put(app->input_queue, input_event, FuriWaitForever);
}

static bool music_remote_signal_callback(uint32_t signal, void* arg, void* context) {
    UNUSED(arg);
    MusicRemoteApp* app = context;
    if(signal == FuriSignalExit) {
        app->running = false;
        return true;
    }
    return false;
}

static void music_remote_rpc_callback(const RpcAppSystemEvent* event, void* context) {
    MusicRemoteApp* app = context;
    RpcAppSystem* rpc = app->rpc;

    if(event->type == RpcAppEventTypeSessionClose) {
        app->rpc = NULL;
        if(!app->shutting_down) {
            music_remote_set_status(app, "Bridge offline");
            view_port_update(app->view_port);
        }
    } else if(event->type == RpcAppEventTypeAppExit) {
        app->running = false;
        if(rpc) rpc_system_app_confirm(rpc, true);
    } else if(event->type == RpcAppEventTypeDataExchange) {
        if(app->shutting_down) {
            if(rpc) rpc_system_app_confirm(rpc, false);
            return;
        }

        if(event->data.type == RpcAppSystemEventDataTypeBytes && event->data.bytes.size) {
            char packet[MUSIC_REMOTE_PACKET_SIZE];
            const size_t copy_size = MIN(event->data.bytes.size, sizeof(packet) - 1);
            memcpy(packet, event->data.bytes.ptr, copy_size);
            packet[copy_size] = '\0';
            music_remote_handle_packet(app, packet);
            if(rpc) rpc_system_app_confirm(rpc, true);
        } else {
            if(rpc) rpc_system_app_confirm(rpc, false);
        }
    } else {
        if(rpc) rpc_system_app_confirm(rpc, false);
    }
}

static void music_remote_handle_input(MusicRemoteApp* app, const InputEvent* event) {
    if(event->key == InputKeyBack && event->type == InputTypeShort) {
        app->running = false;
    } else if(event->type == InputTypeShort) {
        if(event->key == InputKeyOk) {
            music_remote_send_packet(app, "COMMAND", "play_pause");
        } else if(event->key == InputKeyLeft) {
            music_remote_send_packet(app, "COMMAND", "previous");
        } else if(event->key == InputKeyRight) {
            music_remote_send_packet(app, "COMMAND", "next");
        } else if(event->key == InputKeyUp) {
            music_remote_send_packet(app, "COMMAND", "volume_up");
        } else if(event->key == InputKeyDown) {
            music_remote_send_packet(app, "COMMAND", "volume_down");
        }
    }
}

static MusicRemoteApp* music_remote_alloc(void) {
    MusicRemoteApp* app = malloc(sizeof(MusicRemoteApp));
    app->input_queue = furi_message_queue_alloc(8, sizeof(InputEvent));
    app->mutex = furi_mutex_alloc(FuriMutexTypeNormal);
    app->notification = furi_record_open(RECORD_NOTIFICATION);
    app->gui = furi_record_open(RECORD_GUI);
    app->rpc = NULL;
    app->running = true;
    app->shutting_down = false;
    app->connected = false;
    app->playing = false;
    app->position = 0;
    app->duration = 0;
    app->cover_ready = false;
    app->cover_bytes_received = 0;
    app->cover_expected_bytes = 0;
    app->cover_id[0] = '\0';
    memset(app->cover_bitmap, 0, sizeof(app->cover_bitmap));
    strlcpy(app->status, "Open bridge", sizeof(app->status));
    app->source[0] = '\0';
    app->track[0] = '\0';
    app->artist[0] = '\0';
    app->album[0] = '\0';

    app->view_port = view_port_alloc();
    view_port_draw_callback_set(app->view_port, music_remote_draw_callback, app);
    view_port_input_callback_set(app->view_port, music_remote_input_callback, app);
    gui_add_view_port(app->gui, app->view_port, GuiLayerFullscreen);
    return app;
}

static void music_remote_free(MusicRemoteApp* app) {
    app->shutting_down = true;
    if(app->rpc) {
        rpc_system_app_set_callback(app->rpc, NULL, NULL);
        const char* packet = "CLOSED||";
        rpc_system_app_exchange_data(app->rpc, (const uint8_t*)packet, strlen(packet));
        rpc_system_app_send_exited(app->rpc);
        app->rpc = NULL;
    }

    view_port_enabled_set(app->view_port, false);
    gui_remove_view_port(app->gui, app->view_port);
    view_port_free(app->view_port);
    furi_record_close(RECORD_GUI);
    furi_record_close(RECORD_NOTIFICATION);
    furi_mutex_free(app->mutex);
    furi_message_queue_free(app->input_queue);
    free(app);
}

static void music_remote_attach_rpc(MusicRemoteApp* app, const char* args) {
    unsigned long rpc = 0;
    if(args && sscanf(args, "RPC %lX", &rpc) == 1) {
        app->rpc = (RpcAppSystem*)rpc;
        rpc_system_app_set_callback(app->rpc, music_remote_rpc_callback, app);
        rpc_system_app_send_started(app->rpc);
        music_remote_send_packet(app, "READY", "");
        music_remote_set_status(app, "Connected");
        view_port_update(app->view_port);
    }
}

int32_t music_remote_app(void* arg) {
    MusicRemoteApp* app = music_remote_alloc();
    furi_thread_set_signal_callback(furi_thread_get_current(), music_remote_signal_callback, app);
    music_remote_attach_rpc(app, arg);

    while(app->running) {
        InputEvent event;
        while(furi_message_queue_get(app->input_queue, &event, 100) == FuriStatusOk) {
            music_remote_handle_input(app, &event);
            view_port_update(app->view_port);
        }
    }

    furi_thread_set_signal_callback(furi_thread_get_current(), NULL, NULL);
    music_remote_free(app);
    return 0;
}
