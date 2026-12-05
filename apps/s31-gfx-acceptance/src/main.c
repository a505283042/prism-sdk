/* SPDX-License-Identifier: MIT
 * S31 GFX acceptance: real-board Surface negotiation and 1,000 Frame transactions.
 *
 * The APP asks for PANEL_CANVAS, then validates the actual buffer granted by
 * the firmware. Current S31 ESP-IDF firmware deliberately falls back to an
 * APP-owned RGB565 Guest buffer, so flags=0 and ptr!=NULL are expected.
 */
#include <aster_imports.h>
#include <aster_gfx.h>
#include <aster_gfx_engine.h>

#define TEST_WIDTH 460u
#define TEST_HEIGHT 460u
#define TEST_CYCLES 1000u

static aster_handle_t s_surface = ASTER_HANDLE_INVALID;
static aster_ge_t s_ge;
static aster_gfx_cmd_t s_ring[8];
static uint8_t s_arena[64];
static uint32_t s_cycles;
static uint32_t s_commits;
static uint32_t s_cancels;
static uint32_t s_start_ms;

static int fail_init(const char *stage, int32_t rc)
{
    aster_logf(ASTER_LOG_ERROR, "S31_GFX_ACCEPTANCE_FAIL stage=%s rc=%d", stage, rc);
    if (s_surface != ASTER_HANDLE_INVALID) {
        (void)aster_surface_destroy(s_surface);
        s_surface = ASTER_HANDLE_INVALID;
    }
    return rc < 0 ? rc : ASTER_EIO;
}

static void fail_runtime(const char *stage, int32_t rc)
{
    aster_logf(ASTER_LOG_ERROR,
               "S31_GFX_ACCEPTANCE_FAIL stage=%s cycle=%u rc=%d",
               stage, (unsigned)s_cycles, rc);
    aster_app_exit(1);
}

ASTER_APP_EXPORT int aster_app_init(void)
{
    aster_system_info_t system = {.size = sizeof(system), .version = 1};
    int32_t rc = aster_system_get_info(&system, sizeof(system));
    if (rc != ASTER_OK)
        return fail_init("system-info", rc);
    if (system.cpu_arch != ASTER_ARCH_RISCV)
        return fail_init("not-riscv", ASTER_EABI);

    aster_display_info_t display = {.size = sizeof(display), .version = 1};
    rc = aster_display_get_info(0, &display, sizeof(display));
    if (rc != ASTER_OK)
        return fail_init("display-info", rc);
    if (display.width != TEST_WIDTH || display.height != TEST_HEIGHT ||
        display.app_width != TEST_WIDTH || display.app_height != TEST_HEIGHT)
        return fail_init("display-geometry", ASTER_EINVAL);

    aster_surface_desc_t desc = {
        .size = sizeof(desc),
        .version = 1,
        .width = 0,
        .height = 0,
        .format = ASTER_PIXEL_RGB565,
        .flags = ASTER_SURFACE_F_PANEL_CANVAS
    };
    rc = aster_surface_create(&desc, sizeof(desc), &s_surface);
    if (rc != ASTER_OK)
        return fail_init("surface-create", rc);

    aster_surface_buffer_t buffer = {.size = sizeof(buffer), .version = 1};
    rc = aster_surface_acquire(s_surface, &buffer, sizeof(buffer));
    if (rc != ASTER_OK)
        return fail_init("surface-acquire", rc);

    /* Current S31 firmware treats PANEL_CANVAS as a hint and declines it.
     * Do not silently accept an ABI change here: update the acceptance
     * contract if the real board later implements firmware-owned canvases. */
    if (buffer.width != TEST_WIDTH || buffer.height != TEST_HEIGHT ||
        buffer.format != ASTER_PIXEL_RGB565 || buffer.pitch != TEST_WIDTH * 2u ||
        buffer.flags != 0 || buffer.ptr == NULL)
        return fail_init("surface-contract", ASTER_EABI);

    aster_ge_init(&s_ge, s_surface, buffer.width, buffer.height,
                  s_ring, sizeof(s_ring) / sizeof(s_ring[0]),
                  s_arena, sizeof(s_arena));
    aster_app_set_framerate(60);
    s_start_ms = aster_time_now_ms();

    aster_logf(ASTER_LOG_INFO,
               "S31_GFX_ACCEPTANCE_BEGIN board=%s soc=%s width=%u height=%u "
               "flags=%u ptr_nonnull=%u pitch=%u format=%u cycles=%u",
               system.board, system.soc,
               (unsigned)buffer.width, (unsigned)buffer.height,
               (unsigned)buffer.flags, (unsigned)(buffer.ptr != NULL),
               (unsigned)buffer.pitch, (unsigned)buffer.format,
               (unsigned)TEST_CYCLES);
    return ASTER_OK;
}

static void run_cycle(void)
{
    int32_t rc = aster_ge_begin_frame(&s_ge);
    if (rc < 0) {
        fail_runtime("begin", rc);
        return;
    }

    if ((s_cycles & 1u) == 0u) {
        /* Blue full-frame commits are visible on the panel. */
        aster_ge_clear(&s_ge, 0x001fu);
        aster_ge_rect(&s_ge, 12, 12, 96, 48, 0x07e0u);
        rc = aster_ge_present(&s_ge);
        if (rc < 0) {
            fail_runtime("commit", rc);
            return;
        }
        s_commits++;
    } else {
        /* Red draft content must be discarded by Cancel. */
        aster_ge_clear(&s_ge, 0xf800u);
        aster_ge_rect(&s_ge, 12, 12, 96, 48, 0xffe0u);
        rc = aster_ge_error(&s_ge);
        if (rc < 0) {
            fail_runtime("cancel-encode", rc);
            return;
        }
        rc = aster_ge_cancel_frame(&s_ge);
        if (rc < 0) {
            fail_runtime("cancel", rc);
            return;
        }
        s_cancels++;
    }

    s_cycles++;
    if ((s_cycles % 100u) == 0u) {
        aster_logf(ASTER_LOG_INFO,
                   "S31_GFX_ACCEPTANCE_PROGRESS cycles=%u commits=%u cancels=%u",
                   (unsigned)s_cycles, (unsigned)s_commits, (unsigned)s_cancels);
    }

    if (s_cycles == TEST_CYCLES) {
        uint32_t elapsed = aster_time_now_ms() - s_start_ms;
        aster_logf(ASTER_LOG_INFO,
                   "S31_GFX_ACCEPTANCE_DONE cycles=%u commits=%u cancels=%u "
                   "errors=0 elapsed_ms=%u",
                   (unsigned)s_cycles, (unsigned)s_commits,
                   (unsigned)s_cancels, (unsigned)elapsed);
        aster_app_exit(0);
    }
}

ASTER_APP_EXPORT void aster_app_event(const aster_event_t *event)
{
    if (event->type == ASTER_EVENT_FRAME && s_cycles < TEST_CYCLES)
        run_cycle();
}

ASTER_APP_EXPORT void aster_app_stop(void)
{
    if (s_surface != ASTER_HANDLE_INVALID) {
        int32_t rc = aster_surface_destroy(s_surface);
        s_surface = ASTER_HANDLE_INVALID;
        aster_logf(rc == ASTER_OK ? ASTER_LOG_INFO : ASTER_LOG_ERROR,
                   "S31_GFX_ACCEPTANCE_STOP surface_destroy=%d", rc);
    }
}
