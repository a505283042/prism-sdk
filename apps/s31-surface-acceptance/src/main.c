/* SPDX-License-Identifier: MIT
 * FakePod S31 Surface lifecycle acceptance.
 *
 * 40 create/destroy cycles, split across:
 *   - ordinary 460x460 surfaces;
 *   - cancelled Frame transactions followed by destroy;
 *   - destroy while a Frame transaction is still active;
 *   - 128x128 SCALE_FIT surfaces exercising flush, present and Frame publish.
 *
 * Every destroyed handle is checked both with no live Surface and, on the
 * following cycle, while a newer Surface is live. The latter proves that a
 * stale destroy cannot accidentally tear down the replacement Surface.
 */
#include <aster_imports.h>
#include <aster_gfx.h>
#include <aster_gfx_engine.h>

#define TEST_WIDTH 460u
#define TEST_HEIGHT 460u
#define FIT_WIDTH 128u
#define FIT_HEIGHT 128u
#define TEST_CYCLES 40u
#define CASES_PER_KIND 10u
#define EXPECTED_STALE_CHECKS 395u
#define EXPECTED_LIVE_STALE_CALLS 39u

static aster_handle_t s_surface = ASTER_HANDLE_INVALID;
static aster_handle_t s_previous = ASTER_HANDLE_INVALID;
static aster_surface_buffer_t s_buffer;
static aster_ge_t s_ge;
static aster_gfx_cmd_t s_ring[8];
static uint8_t s_arena[64];
static uint16_t s_patch[16 * 16];

static uint32_t s_cycles;
static uint32_t s_simple;
static uint32_t s_cancelled;
static uint32_t s_active_destroy;
static uint32_t s_scale_fit;
static uint32_t s_checks;
static uint32_t s_passes;
static uint32_t s_failures;
static uint32_t s_stale_checks;
static uint32_t s_live_stale_calls;
static uint32_t s_busy_checks;
static uint32_t s_start_ms;

static int32_t check_rc(const char *name, int32_t actual, int32_t expected)
{
    s_checks++;
    if (actual == expected) {
        s_passes++;
        return ASTER_OK;
    }
    s_failures++;
    aster_logf(ASTER_LOG_ERROR,
               "S31_SURFACE_ACCEPTANCE_ASSERT_FAIL check=%s actual=%d expected=%d",
               name, actual, expected);
    return ASTER_EIO;
}

static int32_t check_bool(const char *name, int condition)
{
    s_checks++;
    if (condition) {
        s_passes++;
        return ASTER_OK;
    }
    s_failures++;
    aster_logf(ASTER_LOG_ERROR,
               "S31_SURFACE_ACCEPTANCE_ASSERT_FAIL check=%s actual=0 expected=1",
               name);
    return ASTER_EIO;
}

static int32_t check_stale_handle(aster_handle_t stale, int live_replacement)
{
    aster_surface_buffer_t buffer = {.size = sizeof(buffer), .version = 1};
    int32_t rc;

    if (stale == ASTER_HANDLE_INVALID)
        return ASTER_OK;

    if (live_replacement)
        s_live_stale_calls++;

    rc = aster_surface_acquire(stale, &buffer, sizeof(buffer));
    s_stale_checks++;
    if (check_rc("stale-acquire", rc, ASTER_EBADF) != ASTER_OK)
        return ASTER_EIO;

    rc = aster_surface_present(stale);
    s_stale_checks++;
    if (check_rc("stale-present", rc, ASTER_EBADF) != ASTER_OK)
        return ASTER_EIO;

    rc = aster_surface_flush(stale, s_patch, 0, 0, 1, 1, 1);
    s_stale_checks++;
    if (check_rc("stale-flush", rc, ASTER_EBADF) != ASTER_OK)
        return ASTER_EIO;

    rc = aster_surface_destroy(stale);
    s_stale_checks++;
    if (check_rc("stale-destroy", rc, ASTER_EBADF) != ASTER_OK)
        return ASTER_EIO;

    rc = aster_gfx_exec(stale, NULL, 0, NULL, 0, 0, 0, 0, 0);
    s_stale_checks++;
    return check_rc("stale-gfx-exec", rc, ASTER_EBADF);
}

static int32_t create_current(uint32_t flags, uint32_t width, uint32_t height)
{
    aster_surface_desc_t desc = {
        .size = sizeof(desc),
        .version = 1,
        .width = width,
        .height = height,
        .format = ASTER_PIXEL_RGB565,
        .flags = flags,
    };
    aster_handle_t handle = ASTER_HANDLE_INVALID;
    int32_t rc = aster_surface_create(&desc, sizeof(desc), &handle);
    if (rc != ASTER_OK)
        return rc;

    s_surface = handle;
    if (check_bool("new-handle-nonzero", s_surface != ASTER_HANDLE_INVALID) != ASTER_OK)
        return ASTER_EIO;

    if (s_previous != ASTER_HANDLE_INVALID) {
        if (check_bool("new-handle-differs-from-stale",
                       s_surface != s_previous) != ASTER_OK)
            return ASTER_EIO;
        rc = check_stale_handle(s_previous, 1);
        if (rc != ASTER_OK)
            return rc;

        /* A stale destroy must not have damaged the new live Surface. */
        aster_surface_buffer_t current = {.size = sizeof(current), .version = 1};
        rc = aster_surface_acquire(s_surface, &current, sizeof(current));
        if (check_rc("replacement-still-acquirable", rc, ASTER_OK) != ASTER_OK)
            return ASTER_EIO;
    }

    s_buffer.size = sizeof(s_buffer);
    s_buffer.version = 1;
    rc = aster_surface_acquire(s_surface, &s_buffer, sizeof(s_buffer));
    if (check_rc("surface-acquire", rc, ASTER_OK) != ASTER_OK)
        return ASTER_EIO;

    const uint32_t expected_width = width ? width : TEST_WIDTH;
    const uint32_t expected_height = height ? height : TEST_HEIGHT;
    const uint32_t expected_flags = flags;
    if (check_bool("surface-geometry",
                   s_buffer.width == expected_width &&
                   s_buffer.height == expected_height) != ASTER_OK)
        return ASTER_EIO;
    if (check_bool("surface-buffer",
                   s_buffer.ptr != NULL &&
                   s_buffer.pitch == expected_width * 2u &&
                   s_buffer.format == ASTER_PIXEL_RGB565 &&
                   s_buffer.flags == expected_flags) != ASTER_OK)
        return ASTER_EIO;

    /* Only one Surface may be live for this APP at a time. */
    aster_handle_t second = 0xA5A5A5A5u;
    rc = aster_surface_create(&desc, sizeof(desc), &second);
    s_busy_checks++;
    if (check_rc("second-create-while-live", rc, ASTER_EBUSY) != ASTER_OK)
        return ASTER_EIO;
    return check_bool("busy-create-preserves-output",
                      second == 0xA5A5A5A5u);
}

static int32_t begin_frame_with_draft(void)
{
    aster_ge_init(&s_ge, s_surface, s_buffer.width, s_buffer.height,
                  s_ring, sizeof(s_ring) / sizeof(s_ring[0]),
                  s_arena, sizeof(s_arena));
    int32_t rc = aster_ge_begin_frame(&s_ge);
    if (check_rc("frame-begin", rc, ASTER_OK) != ASTER_OK)
        return ASTER_EIO;

    aster_ge_clear(&s_ge, 0x001Fu);
    aster_ge_rect(&s_ge, 12, 12, 48, 32, 0x07E0u);
    return check_rc("frame-encode", aster_ge_error(&s_ge), ASTER_OK);
}

static int32_t destroy_current(const char *label)
{
    if (s_surface == ASTER_HANDLE_INVALID)
        return check_bool("destroy-has-live-surface", 0);

    const aster_handle_t old = s_surface;
    int32_t rc = aster_surface_destroy(old);
    if (check_rc(label, rc, ASTER_OK) != ASTER_OK)
        return ASTER_EIO;

    s_surface = ASTER_HANDLE_INVALID;
    s_previous = old;

    /* Check invalidation immediately, before another Surface is created. */
    return check_stale_handle(old, 0);
}

static int32_t run_simple_case(void)
{
    int32_t rc = create_current(0, 0, 0);
    if (rc != ASTER_OK)
        return rc;

    rc = aster_surface_present(s_surface);
    if (check_rc("ordinary-present", rc, ASTER_OK) != ASTER_OK)
        return ASTER_EIO;

    rc = destroy_current("ordinary-destroy");
    if (rc == ASTER_OK)
        s_simple++;
    return rc;
}

static int32_t run_cancelled_case(void)
{
    int32_t rc = create_current(0, 0, 0);
    if (rc != ASTER_OK)
        return rc;

    rc = begin_frame_with_draft();
    if (rc != ASTER_OK)
        return rc;

    rc = aster_ge_cancel_frame(&s_ge);
    if (check_rc("frame-cancel", rc, ASTER_OK) != ASTER_OK)
        return ASTER_EIO;

    rc = destroy_current("cancelled-frame-destroy");
    if (rc == ASTER_OK)
        s_cancelled++;
    return rc;
}

static int32_t run_active_destroy_case(void)
{
    int32_t rc = create_current(0, 0, 0);
    if (rc != ASTER_OK)
        return rc;

    rc = begin_frame_with_draft();
    if (rc != ASTER_OK)
        return rc;

    /* Deliberately destroy before END/CANCEL. Firmware must abort the active
     * transaction and release its PSRAM staging cache as part of destroy. */
    rc = destroy_current("active-frame-destroy");
    if (rc == ASTER_OK)
        s_active_destroy++;
    return rc;
}

static int32_t run_scale_fit_case(void)
{
    int32_t rc = create_current(ASTER_SURFACE_F_SCALE_FIT, FIT_WIDTH, FIT_HEIGHT);
    if (rc != ASTER_OK)
        return rc;

    aster_gfx_t gfx;
    aster_gfx_init(&gfx, s_buffer.ptr, s_buffer.width, s_buffer.height, s_buffer.pitch);
    aster_gfx_clear(&gfx, ASTER_BLACK);
    aster_gfx_fill_rect(&gfx, 8, 8, 32, 32, ASTER_GREEN);

    for (uint32_t i = 0; i < sizeof(s_patch) / sizeof(s_patch[0]); i++)
        s_patch[i] = ASTER_MAGENTA;

    rc = aster_surface_flush(s_surface, s_patch, 8, 8, 16, 16, 16);
    if (check_rc("scale-fit-flush", rc, ASTER_OK) != ASTER_OK)
        return ASTER_EIO;

    rc = aster_surface_present(s_surface);
    if (check_rc("scale-fit-present", rc, ASTER_OK) != ASTER_OK)
        return ASTER_EIO;

    rc = begin_frame_with_draft();
    if (rc != ASTER_OK)
        return rc;

    rc = aster_ge_present(&s_ge);
    if (check_bool("scale-fit-frame-present", rc >= 0) != ASTER_OK)
        return ASTER_EIO;

    rc = destroy_current("scale-fit-destroy");
    if (rc == ASTER_OK)
        s_scale_fit++;
    return rc;
}

static void fail_runtime(const char *stage, int32_t rc)
{
    aster_logf(ASTER_LOG_ERROR,
               "S31_SURFACE_ACCEPTANCE_FAIL stage=%s cycle=%u rc=%d",
               stage, (unsigned)s_cycles, rc);
    aster_app_exit(1);
}

ASTER_APP_EXPORT int aster_app_init(void)
{
    aster_system_info_t system = {.size = sizeof(system), .version = 1};
    int32_t rc = aster_system_get_info(&system, sizeof(system));
    if (rc != ASTER_OK)
        return rc;
    if (system.cpu_arch != ASTER_ARCH_RISCV)
        return ASTER_EABI;

    aster_display_info_t display = {.size = sizeof(display), .version = 1};
    rc = aster_display_get_info(0, &display, sizeof(display));
    if (rc != ASTER_OK)
        return rc;
    if (display.width != TEST_WIDTH || display.height != TEST_HEIGHT ||
        display.app_width != TEST_WIDTH || display.app_height != TEST_HEIGHT)
        return ASTER_EABI;

    aster_app_set_framerate(60);
    s_start_ms = aster_time_now_ms();
    aster_logf(ASTER_LOG_INFO,
               "S31_SURFACE_ACCEPTANCE_BEGIN board=%s soc=%s width=%u height=%u cycles=%u",
               system.board, system.soc,
               (unsigned)display.width, (unsigned)display.height,
               (unsigned)TEST_CYCLES);
    return ASTER_OK;
}

ASTER_APP_EXPORT void aster_app_event(const aster_event_t *event)
{
    if (event->type != ASTER_EVENT_FRAME || s_cycles >= TEST_CYCLES)
        return;

    int32_t rc;
    switch (s_cycles % 4u) {
    case 0:
        rc = run_simple_case();
        break;
    case 1:
        rc = run_cancelled_case();
        break;
    case 2:
        rc = run_active_destroy_case();
        break;
    default:
        rc = run_scale_fit_case();
        break;
    }

    if (rc != ASTER_OK) {
        fail_runtime("cycle", rc);
        return;
    }

    s_cycles++;
    if ((s_cycles % 10u) == 0u) {
        aster_logf(ASTER_LOG_INFO,
                   "S31_SURFACE_ACCEPTANCE_PROGRESS cycles=%u checks=%u failures=%u",
                   (unsigned)s_cycles, (unsigned)s_checks, (unsigned)s_failures);
    }

    if (s_cycles == TEST_CYCLES) {
        uint32_t elapsed = aster_time_now_ms() - s_start_ms;
        aster_logf(ASTER_LOG_INFO,
                   "S31_SURFACE_ACCEPTANCE_DONE cycles=%u simple=%u cancelled=%u "
                   "active_destroy=%u scale_fit=%u stale_checks=%u live_stale_calls=%u "
                   "busy_checks=%u checks=%u passes=%u failures=%u elapsed_ms=%u",
                   (unsigned)s_cycles, (unsigned)s_simple, (unsigned)s_cancelled,
                   (unsigned)s_active_destroy, (unsigned)s_scale_fit,
                   (unsigned)s_stale_checks, (unsigned)s_live_stale_calls,
                   (unsigned)s_busy_checks, (unsigned)s_checks, (unsigned)s_passes,
                   (unsigned)s_failures, (unsigned)elapsed);
        aster_app_exit(0);
    }
}

ASTER_APP_EXPORT void aster_app_stop(void)
{
    int32_t cleanup_rc = ASTER_OK;
    if (s_surface != ASTER_HANDLE_INVALID) {
        cleanup_rc = aster_surface_destroy(s_surface);
        if (cleanup_rc == ASTER_OK)
            s_surface = ASTER_HANDLE_INVALID;
    }
    aster_logf(cleanup_rc == ASTER_OK ? ASTER_LOG_INFO : ASTER_LOG_ERROR,
               "S31_SURFACE_ACCEPTANCE_STOP active_surface=%u cleanup_rc=%d",
               (unsigned)(s_surface != ASTER_HANDLE_INVALID), cleanup_rc);
}
