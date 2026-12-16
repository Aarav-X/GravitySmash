#include <wayland-client.h>
#include <gdk/wayland/gdkwayland.h>

void ff_set_click_through(void *surface_ptr, void *display_ptr) {
    GdkSurface *surface = (GdkSurface *)surface_ptr;
    GdkDisplay *display = (GdkDisplay *)display_ptr;
    struct wl_surface *wl_surface = gdk_wayland_surface_get_wl_surface(surface);
    struct wl_compositor *compositor = gdk_wayland_display_get_wl_compositor(display);
    struct wl_display *wl_display = gdk_wayland_display_get_wl_display(display);
    if (!wl_surface || !compositor) return;
    struct wl_region *region = wl_compositor_create_region(compositor);
    if (!region) return;
    wl_surface_set_input_region(wl_surface, region);
    wl_surface_commit(wl_surface);
    wl_region_destroy(region);
    if (wl_display) wl_display_flush(wl_display);
}
