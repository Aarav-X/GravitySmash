//! The windows: the command popover, first-run onboarding, Settings, History
//! and the transparent ink overlay.

use egui::{
    Align, Align2, Color32, CornerRadius, FontId, Frame, Label, Layout, Margin, Pos2, Rect, RichText,
    Sense, Stroke, StrokeKind, Ui, Vec2,
};

use crate::app::{
    App, CurrentTask, InkShape, Pane, PendingConfirm, View, format_ago, format_elapsed, mode_note,
};
use crate::config::{self, PROVIDERS, SPEECH_MODELS};
use crate::history::Entry;
use crate::hotkey;
use crate::theme::{self, Pal, StepStatus};
use crate::worker::{ConnState, ToWorker};

fn with_alpha(c: Color32, a: u8) -> Color32 {
    Color32::from_rgba_unmultiplied(c.r(), c.g(), c.b(), a)
}

// ------------------------------------------------------------------ helpers

fn hint_label(ui: &mut Ui, pal: &Pal, text: &str) {
    ui.add(Label::new(RichText::new(text).size(11.5).color(pal.ink2)).wrap());
}

fn section_action(ui: &mut Ui, pal: &Pal, title: &str, action: &str) -> bool {
    let mut clicked = false;
    ui.horizontal(|ui| {
        ui.label(RichText::new(title).size(11.0).color(pal.ink3));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            if theme::link_button(ui, pal, action).clicked() {
                clicked = true;
            }
        });
    });
    clicked
}

fn field(ui: &mut Ui, pal: &Pal, text: &mut String, hint: &str, width: f32, password: bool) -> egui::Response {
    let edit = egui::TextEdit::singleline(text)
        .hint_text(hint)
        .font(theme::body(13.0))
        .text_color(pal.ink)
        .desired_width(width)
        .password(password)
        .margin(Margin::symmetric(6, 5))
        .frame(Frame::NONE);
    Frame::NONE
        .fill(pal.surface_sunken)
        .corner_radius(7)
        .stroke(Stroke::new(0.5, pal.hairline))
        .inner_margin(Margin::symmetric(1, 1))
        .show(ui, |ui| ui.add(edit))
        .inner
}

fn toggle_row(ui: &mut Ui, pal: &Pal, title: &str, subtitle: &str, on: bool) -> bool {
    let mut changed = false;
    ui.horizontal(|ui| {
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            if theme::switch(ui, pal, on).clicked() {
                changed = true;
            }
            ui.with_layout(Layout::left_to_right(Align::Center), |ui| {
                ui.label(RichText::new(title).size(13.0).color(pal.ink));
            });
        });
    });
    if !subtitle.is_empty() {
        hint_label(ui, pal, subtitle);
    }
    changed
}

fn keycap_row(ui: &mut Ui, pal: &Pal, text: &str) {
    let parts: Vec<&str> = text.split(" + ").collect();
    ui.horizontal(|ui| {
        for (i, part) in parts.iter().enumerate() {
            if i > 0 {
                ui.label(RichText::new("+").size(12.0).color(pal.ink2));
            }
            theme::keycap(ui, pal, part.trim());
        }
    });
}

/// A small painted microphone: an outlined circle with a mic glyph (filled
/// while recording).
fn mic_button(ui: &mut Ui, pal: &Pal, active: bool) -> egui::Response {
    let (rect, resp) = ui.allocate_exact_size(Vec2::splat(28.0), Sense::click());
    let p = ui.painter();
    let c = rect.center();
    if active {
        p.circle_filled(c, 14.0, pal.canopy);
    } else {
        p.circle_stroke(c, 13.4, Stroke::new(1.2, pal.canopy));
    }
    let fg = if active { Color32::WHITE } else { pal.canopy };
    p.rect_filled(
        Rect::from_center_size(c + Vec2::new(0.0, -2.0), Vec2::new(6.0, 9.5)),
        CornerRadius::same(3),
        fg,
    );
    p.line_segment([c + Vec2::new(-5.0, -1.0), c + Vec2::new(-5.0, 2.0)], Stroke::new(1.3, fg));
    p.line_segment([c + Vec2::new(5.0, -1.0), c + Vec2::new(5.0, 2.0)], Stroke::new(1.3, fg));
    p.line_segment([c + Vec2::new(-5.0, 2.0), c + Vec2::new(5.0, 2.0)], Stroke::new(1.3, fg));
    p.line_segment([c + Vec2::new(0.0, 2.0), c + Vec2::new(0.0, 6.0)], Stroke::new(1.3, fg));
    p.line_segment([c + Vec2::new(-3.5, 6.0), c + Vec2::new(3.5, 6.0)], Stroke::new(1.3, fg));
    resp
}

fn status_for(state: ConnState, label: &str, pal: &Pal) -> (String, Color32) {
    match state {
        ConnState::Off => ("Not connected".into(), pal.ink3),
        ConnState::Connecting => ("Connecting".into(), pal.hold),
        ConnState::Unreachable => ("Not reachable".into(), pal.cutaway),
        ConnState::Stopped => ("Stopped".into(), pal.ink3),
        ConnState::Connected => {
            if label.is_empty() || matches!(label, "Paused" | "Listening" | "Idle" | "Ready") {
                ("Ready".into(), pal.landed)
            } else {
                let color = match label {
                    "Working" | "Acting" => pal.canopy,
                    "Thinking" | "Planning" => pal.hold,
                    "Waiting" | "Confirm" => pal.hold,
                    _ => pal.canopy,
                };
                (label.to_string(), color)
            }
        }
    }
}

fn status_text(app: &App, pal: &Pal) -> (String, Color32) {
    status_for(app.state, &app.status_label, pal)
}

// ----------------------------------------------------------------- popover

pub fn popover(ui: &mut Ui, app: &mut App, pal: &Pal) {
    egui::Panel::bottom("ff-footer")
        .frame(Frame::NONE.fill(pal.window_bg).inner_margin(Margin::symmetric(14, 9)))
        .show(ui, |ui| {
            let ctx = ui.ctx().clone();
            ui.horizontal(|ui| {
                if theme::link_button(ui, pal, "History").clicked() {
                    app.open_view(View::History, &ctx);
                }
                if theme::link_button(ui, pal, "Settings").clicked() {
                    app.open_view(View::Settings, &ctx);
                }
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if theme::link_button(ui, pal, "Quit").clicked() {
                        app.quit(&ctx);
                    }
                });
            });
            theme::hairline(ui, pal);
        });

    egui::CentralPanel::default()
        .frame(Frame::NONE.fill(pal.window_bg).inner_margin(Margin::symmetric(14, 12)))
        .show(ui, |ui| {
            egui::ScrollArea::vertical()
                .id_salt("ff-popover-scroll")
                .auto_shrink([false, false])
                .show(ui, |ui| {
                    popover_body(ui, app, pal);
                });
        });
}

fn popover_body(ui: &mut Ui, app: &mut App, pal: &Pal) {
    let ctx = ui.ctx().clone();
    // Header
    ui.horizontal(|ui| {
        theme::drop_mark(ui, 16.0);
        ui.label(RichText::new("Freefall").size(15.5).strong().color(pal.ink));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            let settings_btn = egui::Button::new(RichText::new("\u{2699}").size(15.0).color(pal.ink2))
                .fill(Color32::TRANSPARENT)
                .stroke(Stroke::NONE);
            if ui.add(settings_btn).on_hover_text("Settings").clicked() {
                app.open_view(View::Settings, &ctx);
            }
            let (text, color) = status_text(app, pal);
            ui.label(RichText::new(text).size(11.5).color(pal.ink2));
            theme::status_dot(ui, color);
        });
    });

    // Why the brain is not there.
    if app.state != ConnState::Connected {
        if let Some(note) = app.note.clone() {
            ui.add_space(4.0);
            ui.horizontal_wrapped(|ui| {
                if app.state == ConnState::Unreachable {
                    ui.label(RichText::new("!").size(12.0).strong().color(pal.cutaway));
                } else {
                    ui.spinner();
                }
                ui.add(Label::new(RichText::new(note).size(12.0).color(pal.ink2)).wrap());
            });
            if app.state == ConnState::Unreachable && theme::link_button(ui, pal, "Retry").clicked() {
                app.retry();
            }
        }
    } else {
        let provider = app
            .provider
            .clone()
            .filter(|p| !p.is_empty())
            .unwrap_or_else(|| app.cfg.provider.clone());
        let what = match app.cfg.private() {
            Some(name) => format!("{name} only"),
            None => "the whole screen".into(),
        };
        ui.add_space(4.0);
        ui.horizontal(|ui| {
            theme::status_dot(ui, pal.canopy);
            ui.add(
                Label::new(
                    RichText::new(format!("Sending {what} and voice to {provider}"))
                        .size(12.0)
                        .color(pal.ink2),
                )
                .truncate(),
            );
        });
    }

    // Ask field.
    ui.add_space(8.0);
    let recording = app.recording.is_some();
    let frame_resp = Frame::NONE
        .fill(pal.surface_sunken)
        .corner_radius(8)
        .inner_margin(Margin::symmetric(6, 4))
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                if mic_button(ui, pal, recording)
                    .on_hover_text(if recording {
                        "Stop listening"
                    } else {
                        "Talk: hold your shortcut"
                    })
                    .clicked()
                {
                    app.toggle_recording();
                }
                // Google speech: a browser window listens and each sentence
                // arrives here as a task (the audio goes to the browser's
                // speech service, not to Freefall).
                let speech_open = app.speech.is_some();
                let gbtn = egui::Button::new(
                    RichText::new("\u{1F310}").size(13.0).color(if speech_open { pal.canopy } else { pal.ink2 }),
                )
                .fill(Color32::TRANSPARENT)
                .stroke(Stroke::NONE);
                if ui
                    .add(gbtn)
                    .on_hover_text(if speech_open {
                        "Google speech is open (click to close it)"
                    } else {
                        "Speak with Google speech: opens a browser window; its audio goes to the speech service, each sentence becomes a task"
                    })
                    .clicked()
                {
                    app.toggle_google_speech();
                }
                let width = (ui.available_width() - 4.0).max(80.0);
                let resp = ui.add(
                    egui::TextEdit::singleline(&mut app.draft)
                        .id_salt("ff-ask")
                        .hint_text("Ask Freefall to do something")
                        .font(theme::body(13.5))
                        .text_color(pal.ink)
                        .desired_width(width)
                        .margin(Margin::symmetric(4, 6))
                        .frame(Frame::NONE),
                );
                if app.ask_focus {
                    resp.request_focus();
                    app.ask_focus = false;
                }
                if resp.has_focus()
                    && ui.input(|i| i.key_pressed(egui::Key::Enter))
                    && !app.draft.trim().is_empty()
                {
                    let text = app.draft.clone();
                    app.ask(&text, false);
                }
            });
        });
    let stroke_color = if frame_resp.response.has_focus() {
        with_alpha(pal.canopy, 150)
    } else {
        pal.hairline
    };
    let stroke_w = if frame_resp.response.has_focus() { 1.5 } else { 0.5 };
    ui.painter().rect_stroke(
        frame_resp.response.rect,
        CornerRadius::same(8),
        Stroke::new(stroke_w, stroke_color),
        StrokeKind::Inside,
    );

    if recording {
        let secs = app.recording.as_ref().map(|r| r.seconds()).unwrap_or(0.0);
        ui.horizontal(|ui| {
            theme::status_dot(ui, pal.cutaway);
            ui.label(
                RichText::new(format!("Listening... {secs:.1} s (release to send)"))
                    .size(11.5)
                    .color(pal.ink2),
            );
        });
    }

    // Talk hint.
    ui.add_space(2.0);
    let keys = hotkey::display_talk(&app.cfg.talk_hotkey);
    ui.horizontal_wrapped(|ui| {
        ui.label(RichText::new("Hold").size(11.5).color(pal.ink2));
        theme::keycap(ui, pal, &keys);
        ui.label(RichText::new("to talk from any app").size(11.5).color(pal.ink2));
    });

    // Confirm request from the brain.
    if let Some(c) = app.confirm.clone() {
        ui.add_space(6.0);
        confirm_card(ui, app, pal, &c);
    }

    // Mode segments + note.
    ui.add_space(8.0);
    let mut mode = app.cfg.mode;
    let drive_allowed = app.cfg.drive_consent;
    let background_allowed = app.cfg.private().is_some();
    if theme::mode_segments(ui, pal, &mut mode, drive_allowed, background_allowed) {
        app.set_mode(mode);
    }
    ui.add_space(4.0);
    hint_label(ui, pal, &mode_note(&app.cfg));

    // Answer card.
    if let Some(answer) = app.answer.clone() {
        ui.add_space(8.0);
        theme::hairline(ui, pal);
        ui.add_space(8.0);
        answer_card(ui, app, pal, &answer);
    }

    // Now.
    if let Some(t) = app.current.clone() {
        ui.add_space(8.0);
        theme::hairline(ui, pal);
        ui.add_space(8.0);
        now_card(ui, app, pal, &t);
    }

    // Recent (the latest three).
    ui.add_space(8.0);
    theme::hairline(ui, pal);
    ui.add_space(8.0);
    if section_action(ui, pal, "Recent", "See all") {
        app.open_view(View::History, &ctx);
    }
    if app.history.entries.is_empty() {
        hint_label(ui, pal, "Nothing yet. Ask for something above.");
    } else {
        for e in app.history.recent(3).to_vec() {
            ui.horizontal(|ui| {
                theme::step_glyph(
                    ui,
                    pal,
                    if e.landed() {
                        StepStatus::Done
                    } else {
                        StepStatus::Failed
                    },
                    0.0,
                );
                ui.add(Label::new(RichText::new(&e.title).size(13.0).color(pal.ink)).truncate());
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.label(RichText::new(format_ago(e.started)).size(10.5).color(pal.ink3));
                    ui.label(
                        RichText::new(theme::format_duration(e.duration_s))
                            .font(theme::doc(11.0))
                            .color(pal.ink3),
                    );
                });
            });
        }
    }
}

fn confirm_card(ui: &mut Ui, app: &mut App, pal: &Pal, c: &PendingConfirm) {
    let remaining = c.remaining();
    Frame::NONE
        .fill(pal.surface_sunken)
        .corner_radius(CornerRadius::same(10))
        .stroke(Stroke::new(1.0, with_alpha(pal.hold, 150)))
        .inner_margin(Margin::same(10))
        .show(ui, |ui| {
            ui.set_width(ui.available_width());
            ui.horizontal(|ui| {
                ui.label(RichText::new("Confirm").size(12.0).strong().color(pal.hold));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    ui.label(
                        RichText::new(format!("in {} s", remaining.ceil().max(0.0) as i64))
                            .font(theme::doc(11.5))
                            .color(pal.hold),
                    );
                });
            });
            ui.add(Label::new(RichText::new(&c.request.summary).size(13.0).color(pal.ink)).wrap());
            ui.add_space(4.0);
            ui.horizontal(|ui| {
                if theme::primary_button(ui, pal, "Do it now").clicked() {
                    app.answer_confirm(true);
                }
                if theme::secondary_button(ui, pal, "Cancel").clicked() {
                    app.answer_confirm(false);
                }
            });
            hint_label(
                ui,
                pal,
                "If you don't choose Now, Freefall does not do it.",
            );
        });
}

fn answer_card(ui: &mut Ui, app: &mut App, pal: &Pal, answer: &str) {
    let title = if app.answer_problem { "What happened" } else { "Answer" };
    let mut dismiss = false;
    theme::card_with(ui, pal, |ui| {
        ui.horizontal(|ui| {
            ui.label(RichText::new(title).size(11.0).color(pal.ink3));
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if theme::link_button(ui, pal, "Dismiss").clicked() {
                    dismiss = true;
                }
            });
        });
        ui.add(
            Label::new(RichText::new(answer).size(13.0).color(pal.ink)).selectable(true).wrap(),
        );
        ui.add_space(2.0);
        ui.horizontal(|ui| {
            if theme::secondary_button(ui, pal, "Copy").clicked() {
                ui.ctx().copy_text(answer.to_string());
                app.answer_note = Some("Copied".into());
            }
            if !app.answer_problem
                && theme::secondary_button(ui, pal, "Insert").clicked()
            {
                let _ = app.worker_tx().send(ToWorker::InsertAnswer(answer.to_string()));
                app.answer_note = Some("Typing it in...".into());
            }
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                if let Some(note) = &app.answer_note {
                    ui.label(RichText::new(note).size(11.0).color(pal.ink2));
                }
            });
        });
    });
    if dismiss {
        app.answer = None;
        app.answer_note = None;
    }
}

fn now_card(ui: &mut Ui, app: &mut App, pal: &Pal, t: &CurrentTask) {
    theme::section_header(ui, pal, "Now");
    let time = ui.input(|i| i.time) as f32;
    let elapsed = t.started.elapsed().as_secs_f64();
    let mut stop = false;
    theme::card_with(ui, pal, |ui| {
        ui.horizontal(|ui| {
            ui.add(Label::new(RichText::new(&t.title).size(13.5).strong().color(pal.ink)).truncate());
            ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                // Stop pill
                let btn = egui::Button::new(
                    RichText::new("\u{25A0} Stop").size(11.5).color(pal.ink),
                )
                .fill(pal.surface)
                .stroke(Stroke::new(0.5, pal.hairline_strong))
                .corner_radius(CornerRadius::same(10));
                if ui.add_sized([52.0, 22.0], btn).clicked() {
                    stop = true;
                }
                ui.label(
                    RichText::new(format_elapsed(elapsed))
                        .font(theme::doc(11.5))
                        .color(pal.ink2),
                );
            });
        });
        if let Some(c) = &app.confirm {
            hint_label(
                ui,
                pal,
                &format!("Waiting for you: in {} s", c.remaining().ceil().max(0.0) as i64),
            );
        }
        for s in &t.steps {
            ui.horizontal(|ui| {
                theme::step_glyph(ui, pal, s.status, time);
                let text = RichText::new(&s.line)
                    .size(12.5)
                    .color(if s.status == StepStatus::Todo {
                        pal.ink3
                    } else {
                        pal.ink
                    });
                let text = if matches!(s.status, StepStatus::Active | StepStatus::Waiting) {
                    text.strong()
                } else {
                    text
                };
                ui.add(Label::new(text).truncate());
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if let Some(sec) = s.total_s {
                        ui.label(
                            RichText::new(format!("{sec:.1} s"))
                                .font(theme::doc(11.0))
                                .color(pal.ink3),
                        );
                    } else if s.status == StepStatus::Waiting {
                        ui.label(RichText::new("waiting").size(11.0).color(pal.hold));
                    }
                });
            });
        }
    });
    if stop {
        app.stop();
    }
}

// -------------------------------------------------------------- onboarding

pub fn onboarding(ui: &mut Ui, app: &mut App, pal: &Pal) {
    Frame::NONE
        .inner_margin(Margin::symmetric(32, 24))
        .fill(pal.window_bg)
        .show(ui, |ui| {
            ui.set_min_width(ui.available_width());
            ui.horizontal(|ui| {
                theme::drop_mark(ui, 30.0);
                ui.vertical(|ui| {
                    ui.label(RichText::new("Freefall").size(22.0).strong().color(pal.ink));
                    ui.label(
                        RichText::new("Ask, watch, stop. Open source, model-agnostic.")
                            .size(12.0)
                            .color(pal.ink2),
                    );
                });
            });
            ui.add_space(14.0);
            let steps = ["Agent", "Share", "Voice"];
            ui.horizontal(|ui| {
                for (i, name) in steps.iter().enumerate() {
                    let active = i == app.onboarding_step;
                    let color = if active { pal.canopy } else { pal.ink3 };
                    ui.label(
                        RichText::new(format!("{}. {name}", i + 1))
                            .size(12.0)
                            .strong()
                            .color(color),
                    );
                    if i < steps.len() - 1 {
                        ui.label(RichText::new("·").size(12.0).color(pal.ink3));
                    }
                }
            });
            theme::hairline(ui, pal);
            ui.add_space(12.0);

            egui::ScrollArea::vertical()
                .id_salt("ff-onboarding-scroll")
                .auto_shrink([false, false])
                .max_height(ui.available_height() - 52.0)
                .show(ui, |ui| match app.onboarding_step {
                    0 => onboarding_agent(ui, app, pal),
                    1 => onboarding_share(ui, app, pal),
                    _ => onboarding_voice(ui, app, pal),
                });

            ui.add_space(8.0);
            theme::hairline(ui, pal);
            ui.add_space(8.0);
            let step = app.onboarding_step;
            let mut next = false;
            let mut back = false;
            ui.horizontal(|ui| {
                if step > 0 && theme::link_button(ui, pal, "Back").clicked() {
                    back = true;
                }
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    let label = match step {
                        0 => "Continue",
                        1 => "I understand",
                        _ => "Done",
                    };
                    let enabled = match step {
                        1 => {
                            app.onboarding_consent
                                && (app.cfg.private().is_none()
                                    || !app.cfg.private_app.trim().is_empty())
                        }
                        _ => true,
                    };
                    if ui.add_enabled(enabled, egui::Button::new(
                        RichText::new(label).size(12.5).strong().color(Color32::WHITE),
                    )
                    .fill(pal.canopy)
                    .stroke(Stroke::new(1.0, pal.canopy_hi))
                    .corner_radius(CornerRadius::same(7))
                    .min_size(Vec2::new(110.0, 30.0)))
                    .clicked()
                    {
                        next = true;
                    }
                });
            });
            if back && app.onboarding_step > 0 {
                app.onboarding_step -= 1;
            }
            if next {
                if step < 2 {
                    app.onboarding_step += 1;
                } else {
                    if let Err(e) = app.secrets.save() {
                        app.onboarding_note = Some(e);
                    }
                    app.cfg.onboarded = true;
                    app.onboarding_consent = false;
                    app.apply_config();
                    app.ask_focus = true;
                    let ctx = ui.ctx().clone();
                    app.open_view(View::Popover, &ctx);
                }
            }
        });
}

fn onboarding_agent(ui: &mut Ui, app: &mut App, pal: &Pal) {
    ui.label(RichText::new("Pick the model").size(18.0).strong().color(pal.ink));
    hint_label(
        ui,
        pal,
        "The Demo model needs no key and never clicks anything. A hosted model can see your screen and act, within the mode you pick.",
    );
    ui.add_space(8.0);
    ui.label(RichText::new("Provider").size(12.0).color(pal.ink2));
    let current_label = PROVIDERS
        .iter()
        .find(|p| app.cfg.vendor().eq_ignore_ascii_case(p.vendor))
        .map(|p| p.label)
        .unwrap_or("Custom");
    egui::ComboBox::from_id_salt("ff-onboarding-provider")
        .width(300.0)
        .selected_text(current_label)
        .show_ui(ui, |ui| {
            for p in PROVIDERS {
                let selected = app.cfg.vendor().eq_ignore_ascii_case(p.vendor);
                if ui.selectable_label(selected, p.label).clicked() {
                    app.cfg.provider = format!("{}:{}", p.vendor, p.default_model);
                    app.onboarding_key_vendor = p.vendor.to_string();
                }
            }
        });
    ui.add_space(6.0);
    ui.label(RichText::new("Model").size(12.0).color(pal.ink2));
    let vendor = app.cfg.vendor().to_string();
    let (_, model) = config::split_provider(&app.cfg.provider);
    let mut model_draft = model.to_string();
    if field(ui, pal, &mut model_draft, "model name", 300.0, false).changed() {
        app.cfg.provider = format!("{vendor}:{}", model_draft.trim());
    }
    if let Some(opt) = PROVIDERS.iter().find(|p| p.vendor == vendor) {
        if opt.needs_key {
            ui.add_space(8.0);
            ui.label(
                RichText::new(format!("{} API key (optional now)", opt.label))
                    .size(12.0)
                    .color(pal.ink2),
            );
            ui.horizontal(|ui| {
                let key = config::key_env(opt.vendor).unwrap_or("API key");
                field(ui, pal, &mut app.onboarding_key, key, 230.0, true);
                if theme::secondary_button(ui, pal, "Save key").clicked() {
                    app.secrets.set(opt.vendor, &app.onboarding_key);
                    app.onboarding_key.clear();
                    match app.secrets.save() {
                        Ok(()) => {
                            app.onboarding_note =
                                Some("Key saved, encrypted with Windows DPAPI.".into());
                        }
                        Err(e) => app.onboarding_note = Some(e),
                    }
                }
            });
            let has = app.secrets.get(opt.vendor).is_some();
            hint_label(
                ui,
                pal,
                if has {
                    "A key is saved for this provider."
                } else {
                    "You can also add the key later in Settings > Models."
                },
            );
        }
    }
    if let Some(note) = &app.onboarding_note {
        hint_label(ui, pal, note);
    }
}

fn onboarding_share(ui: &mut Ui, app: &mut App, pal: &Pal) {
    ui.label(
        RichText::new("What leaves your PC")
            .size(18.0)
            .strong()
            .color(pal.ink),
    );
    hint_label(
        ui,
        pal,
        "While you use Freefall, the screen you share and your voice when you hold the talk key go to the model provider you chose. The brain runs on this PC; keys stay encrypted on this PC. Nothing is captured or sent before you accept below.",
    );
    ui.add_space(10.0);
    ui.label(RichText::new("Share").size(12.0).color(pal.ink2));
    ui.horizontal(|ui| {
        let private = app.cfg.private().is_some();
        if theme::link_button(ui, pal, if !private { "● Whole screen" } else { "○ Whole screen" }).clicked() {
            app.cfg.private_app.clear();
        }
        if theme::link_button(ui, pal, if private { "● Private mode: one app" } else { "○ Private mode: one app" }).clicked()
        {
            if app.cfg.private_app.trim().is_empty() {
                app.cfg.private_app = "notepad".into();
            }
        }
    });
    if app.cfg.private().is_some() {
        ui.horizontal(|ui| {
            ui.label(RichText::new("App (exe name)").size(12.0).color(pal.ink2));
            let mut name = app.cfg.private_app.clone();
            if field(ui, pal, &mut name, "notepad", 170.0, false).changed() {
                app.cfg.private_app = name;
            }
        });
        hint_label(
            ui,
            pal,
            "Only that app's windows are sent; everything else is blacked out, and Freefall reads and acts in that app only.",
        );
    } else {
        hint_label(
            ui,
            pal,
            "Every window on your main display streams to the model while Freefall runs, plus your voice and the text of the app you are using.",
        );
    }
    ui.add_space(12.0);
    let mut consent = app.onboarding_consent;
    ui.checkbox(
        &mut consent,
        RichText::new("I understand what is shared and with whom.").size(13.0).color(pal.ink),
    );
    app.onboarding_consent = consent;
    ui.add_space(6.0);
    hint_label(
        ui,
        pal,
        "You can change all of this later in Settings > Privacy. Esc twice always stops everything.",
    );
}

fn onboarding_voice(ui: &mut Ui, app: &mut App, pal: &Pal) {
    ui.label(RichText::new("Hold to talk").size(18.0).strong().color(pal.ink));
    ui.add_space(4.0);
    let keys = hotkey::display_talk(&app.cfg.talk_hotkey);
    ui.horizontal(|ui| {
        ui.label(RichText::new("Hold").size(15.0).strong().color(pal.ink));
        keycap_row(ui, pal, &keys);
        ui.label(RichText::new("to talk, in any app.").size(15.0).strong().color(pal.ink));
    });
    hint_label(
        ui,
        pal,
        "Hold the shortcut, speak, then let go to send. You can always type instead. The microphone opens only while you hold the keys.",
    );
    ui.add_space(10.0);
    ui.label(RichText::new("Change the shortcut").size(12.0).color(pal.ink2));
    ui.horizontal(|ui| {
        field(ui, pal, &mut app.hotkey_draft, "ctrl+space", 160.0, false);
        if theme::secondary_button(ui, pal, "Apply").clicked() {
            if hotkey::parse_talk(app.hotkey_draft.trim()).is_some() {
                app.cfg.talk_hotkey = app.hotkey_draft.trim().to_ascii_lowercase();
                app.hotkey_note = None;
            } else {
                app.hotkey_note =
                    Some("Use a modifier plus a key, for example ctrl+space or alt+shift+d.".into());
            }
        }
    });
    if let Some(note) = &app.hotkey_note {
        hint_label(ui, pal, note);
    }
    ui.add_space(10.0);
    ui.label(RichText::new("Speech to text").size(12.0).color(pal.ink2));
    field(ui, pal, &mut app.cfg.stt, "brain default", 280.0, false);
    hint_label(
        ui,
        pal,
        "For example openai:gpt-4o-mini-transcribe. Leave empty for the brain's default. Audio is captured at the device's rate and sent as 24 kHz mono.",
    );
    ui.add_space(10.0);
    hint_label(ui, pal, "Esc twice always stops everything, in any app.");
}

// ---------------------------------------------------------------- settings

pub fn settings(ui: &mut Ui, app: &mut App, pal: &Pal) {
    egui::Panel::left("ff-settings-nav")
        .exact_size(158.0)
        .resizable(false)
        .frame(
            Frame::NONE
                .fill(pal.surface_sunken)
                .inner_margin(Margin::symmetric(10, 14)),
        )
        .show(ui, |ui| {
            ui.label(RichText::new("Settings").size(15.0).strong().color(pal.ink));
            ui.add_space(8.0);
            for p in Pane::ALL {
                let selected = app.pane == p;
                let btn = egui::Button::new(
                    RichText::new(p.title())
                        .size(13.0)
                        .color(if selected { pal.ink } else { pal.ink2 }),
                )
                .fill(if selected { pal.canopy_soft } else { Color32::TRANSPARENT })
                .stroke(Stroke::NONE)
                .corner_radius(CornerRadius::same(6))
                .min_size(Vec2::new(ui.available_width(), 28.0));
                if ui.add(btn).clicked() {
                    app.pane = p;
                }
            }
        });

    egui::CentralPanel::default()
        .frame(Frame::NONE.fill(pal.window_bg).inner_margin(Margin::symmetric(22, 14)))
        .show(ui, |ui| {
            let ctx = ui.ctx().clone();
            ui.horizontal(|ui| {
                ui.label(
                    RichText::new(app.pane.title())
                        .size(19.0)
                        .strong()
                        .color(pal.ink),
                );
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if theme::secondary_button(ui, pal, "Done").clicked() {
                        app.open_view(View::Popover, &ctx);
                    }
                });
            });
            ui.add_space(4.0);
            theme::hairline(ui, pal);
            ui.add_space(8.0);
            egui::ScrollArea::vertical()
                .id_salt("ff-settings-scroll")
                .auto_shrink([false, false])
                .show(ui, |ui| match app.pane {
                    Pane::General => settings_general(ui, app, pal),
                    Pane::Voice => settings_voice(ui, app, pal),
                    Pane::Models => settings_models(ui, app, pal),
                    Pane::Safety => settings_safety(ui, app, pal),
                    Pane::Shortcuts => settings_shortcuts(ui, app, pal),
                    Pane::Privacy => settings_privacy(ui, app, pal),
                    Pane::About => settings_about(ui, app, pal),
                });
        });
}

fn apply_button(ui: &mut Ui, app: &mut App, pal: &Pal, label: &str) {
    ui.add_space(10.0);
    ui.horizontal(|ui| {
        if theme::primary_button(ui, pal, label).clicked() {
            app.apply_config();
            app.save_note = Some("Saved.".into());
        }
        if let Some(note) = &app.save_note {
            ui.label(RichText::new(note).size(11.5).color(pal.ink2));
        }
    });
}

fn settings_general(ui: &mut Ui, app: &mut App, pal: &Pal) {
    theme::section_header(ui, pal, "Behaviour");
    ui.label(RichText::new("Input mode").size(13.0).color(pal.ink));
    let mut mode = app.cfg.mode;
    let drive_allowed = app.cfg.drive_consent;
    let background_allowed = app.cfg.private().is_some();
    if theme::mode_segments(ui, pal, &mut mode, drive_allowed, background_allowed) {
        app.set_mode(mode);
    }
    hint_label(ui, pal, &mode_note(&app.cfg));
    ui.add_space(8.0);
    if toggle_row(
        ui,
        pal,
        "Show the companion overlay",
        "Drawings and ink shapes appear on screen while a task runs.",
        app.cfg.overlay,
    ) {
        app.cfg.overlay = !app.cfg.overlay;
        if !app.cfg.overlay {
            app.ink.clear();
        }
        app.apply_config();
    }
    ui.add_space(6.0);
    if toggle_row(
        ui,
        pal,
        "Start the brain automatically",
        "When nothing answers at the brain URL, Freefall starts one with your model and keys.",
        app.cfg.start_brain,
    ) {
        app.cfg.start_brain = !app.cfg.start_brain;
        app.apply_config();
    }
    ui.add_space(10.0);
    theme::section_header(ui, pal, "Setup");
    ui.horizontal(|ui| {
        if theme::secondary_button(ui, pal, "Run onboarding again").clicked() {
            app.onboarding_step = 0;
            app.onboarding_consent = false;
            app.onboarding_note = None;
            let ctx = ui.ctx().clone();
            app.open_view(View::Onboarding, &ctx);
        }
        hint_label(ui, pal, "Your settings and consent stay.");
    });
}

fn settings_voice(ui: &mut Ui, app: &mut App, pal: &Pal) {
    theme::section_header(ui, pal, "Push to talk");
    ui.label(RichText::new("Hold this shortcut to talk from any app").size(13.0).color(pal.ink));
    ui.horizontal(|ui| {
        field(ui, pal, &mut app.hotkey_draft, "ctrl+space", 180.0, false);
        if theme::secondary_button(ui, pal, "Apply").clicked() {
            if hotkey::parse_talk(app.hotkey_draft.trim()).is_some() {
                app.cfg.talk_hotkey = app.hotkey_draft.trim().to_ascii_lowercase();
                app.hotkey_note = None;
                app.apply_config();
            } else {
                app.hotkey_note =
                    Some("Use a modifier plus a key, for example ctrl+space or alt+shift+d.".into());
            }
        }
    });
    if let Some(note) = &app.hotkey_note {
        hint_label(ui, pal, note);
    }
    hint_label(
        ui,
        pal,
        "The microphone opens while you hold the keys and closes on release. Audio is sent as 24 kHz mono PCM16.",
    );
    ui.add_space(10.0);
    theme::section_header(ui, pal, "Speech to text");
    ui.label(RichText::new("Speech model").size(13.0).color(pal.ink));
    let current = SPEECH_MODELS
        .iter()
        .find(|m| m.spec == app.cfg.stt.trim())
        .map(|m| m.label)
        .unwrap_or("Custom");
    egui::ComboBox::from_id_salt("ff-stt-model")
        .width(280.0)
        .selected_text(current)
        .show_ui(ui, |ui| {
            for m in SPEECH_MODELS {
                if ui
                    .selectable_label(app.cfg.stt.trim() == m.spec, m.label)
                    .clicked()
                {
                    app.cfg.stt = m.spec.to_string();
                }
            }
        });
    let note = SPEECH_MODELS
        .iter()
        .find(|m| m.spec == app.cfg.stt.trim())
        .map(|m| m.note)
        .unwrap_or("Any brain speech spec works here, e.g. groq:whisper-large-v3-turbo.");
    ui.horizontal(|ui| {
        ui.label(RichText::new("Spec").size(12.0).color(pal.ink2));
        field(ui, pal, &mut app.cfg.stt, "brain default", 240.0, false);
    });
    hint_label(ui, pal, note);
    hint_label(
        ui,
        pal,
        "A key for the chosen voice provider goes in Settings > Models. Audio is captured at the device's rate and sent as 24 kHz mono.",
    );
    apply_button(ui, app, pal, "Save & reconnect");
}

fn settings_models(ui: &mut Ui, app: &mut App, pal: &Pal) {
    theme::section_header(ui, pal, "Brain");
    ui.horizontal(|ui| {
        ui.label(RichText::new("Brain URL").size(13.0).color(pal.ink));
        field(ui, pal, &mut app.cfg.brain_url, config::DEFAULT_BRAIN_URL, 300.0, false);
    });
    if app.brain_override.is_some() {
        hint_label(ui, pal, "Started with --brain; that address is used.");
    }
    let note = app.note.clone();
    if let Some(n) = note {
        hint_label(ui, pal, &n);
    }
    if toggle_row(
        ui,
        pal,
        "Start the brain automatically",
        "When nothing answers at a local brain URL, start a bundled brain with your model and keys.",
        app.cfg.start_brain,
    ) {
        app.cfg.start_brain = !app.cfg.start_brain;
    }
    ui.add_space(8.0);
    theme::section_header(ui, pal, "Provider and model");
    let current_label = PROVIDERS
        .iter()
        .find(|p| app.cfg.vendor().eq_ignore_ascii_case(p.vendor))
        .map(|p| p.label)
        .unwrap_or("Custom");
    egui::ComboBox::from_id_salt("ff-settings-provider")
        .width(240.0)
        .selected_text(current_label)
        .show_ui(ui, |ui| {
            for p in PROVIDERS {
                let selected = app.cfg.vendor().eq_ignore_ascii_case(p.vendor);
                if ui.selectable_label(selected, p.label).clicked() {
                    app.cfg.provider = format!("{}:{}", p.vendor, p.default_model);
                    app.key_vendor = p.vendor.to_string();
                }
            }
        });
    ui.add_space(4.0);
    ui.horizontal(|ui| {
        ui.label(RichText::new("Model").size(13.0).color(pal.ink));
        let vendor = app.cfg.vendor().to_string();
        let (_, model) = config::split_provider(&app.cfg.provider);
        let mut model_draft = model.to_string();
        if field(ui, pal, &mut model_draft, "model", 240.0, false).changed() {
            app.cfg.provider = format!("{vendor}:{}", model_draft.trim());
        }
    });
    ui.horizontal(|ui| {
        ui.label(RichText::new("Decider").size(13.0).color(pal.ink));
        field(ui, pal, &mut app.cfg.decider, "local", 180.0, false);
    });
    hint_label(
        ui,
        pal,
        "The provider, model and decider are passed to a brain this app starts; changing them reconnects.",
    );

    ui.add_space(10.0);
    theme::section_header(ui, pal, "API keys");
    let key_vendors: Vec<(&str, &str, &str)> = config::KEY_VENDORS
        .iter()
        .map(|(v, l)| (*v, *l, config::key_env(v).unwrap_or("API key")))
        .collect();
    let selected_label = key_vendors
        .iter()
        .find(|(v, _, _)| *v == app.key_vendor)
        .map(|(_, l, _)| *l)
        .unwrap_or("OpenAI");
    egui::ComboBox::from_id_salt("ff-settings-key-vendor")
        .width(150.0)
        .selected_text(selected_label)
        .show_ui(ui, |ui| {
            for (v, l, _) in &key_vendors {
                if ui.selectable_label(app.key_vendor == *v, *l).clicked() {
                    app.key_vendor = (*v).to_string();
                    app.key_draft.clear();
                }
            }
        });
    let vendor = app.key_vendor.clone();
    let env_name = config::key_env(&vendor).unwrap_or("API key");
    let saved = app.secrets.get(&vendor).is_some();
    ui.horizontal(|ui| {
        if saved {
            ui.label(RichText::new("Saved, encrypted with Windows DPAPI.").size(12.0).color(pal.ink2));
            if theme::secondary_button(ui, pal, "Remove").clicked() {
                app.secrets.set(&vendor, "");
                app.save_note = app.save_secrets().err();
            }
        } else {
            field(ui, pal, &mut app.key_draft, env_name, 230.0, true);
            if ui
                .add_enabled(
                    !app.key_draft.trim().is_empty(),
                    egui::Button::new(RichText::new("Save key").size(12.5)),
                )
                .clicked()
            {
                app.secrets.set(&vendor, &app.key_draft);
                app.key_draft.clear();
                match app.save_secrets() {
                    Ok(()) => app.save_note = Some("Key saved.".into()),
                    Err(e) => app.save_note = Some(e),
                }
            }
        }
    });
    hint_label(
        ui,
        pal,
        "Keys stay encrypted on this PC and are handed only to the brain this app starts, as that process's environment: never over the network, never to files or logs. A brain you start yourself uses its own environment.",
    );
    apply_button(ui, app, pal, "Save & reconnect");
}

fn settings_safety(ui: &mut Ui, app: &mut App, pal: &Pal) {
    theme::section_header(ui, pal, "Safety");
    if toggle_row(
        ui,
        pal,
        "Ask before sending, deleting, paying or entering a password",
        "Everything else runs without asking. Off: Freefall never asks (an external brain may still ask).",
        app.cfg.confirmations,
    ) {
        app.cfg.confirmations = !app.cfg.confirmations;
        app.apply_config();
    }
    ui.add_space(8.0);
    if toggle_row(
        ui,
        pal,
        "Allow Drive mode",
        "Drive uses your real mouse and keyboard. Press Esc twice to stop.",
        app.cfg.drive_consent,
    ) {
        app.cfg.drive_consent = !app.cfg.drive_consent;
        if !app.cfg.drive_consent && app.cfg.mode == freefall_client_core::protocol::Mode::Drive {
            app.cfg.mode = freefall_client_core::protocol::Mode::DryRun;
        }
        app.apply_config();
    }
    ui.add_space(8.0);
    ui.horizontal(|ui| {
        ui.label(RichText::new("Stop").size(13.0).color(pal.ink));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            ui.label(RichText::new("Esc twice, always on").size(12.0).color(pal.ink2));
        });
    });
    ui.add_space(6.0);
    ui.label(RichText::new("Confirmation countdown").size(13.0).color(pal.ink));
    hint_label(
        ui,
        pal,
        "A confirmation waits up to the brain's countdown (about 60 s). If you don't choose Now, Freefall does not do it. Esc cancels a pending confirmation.",
    );
}

fn settings_shortcuts(ui: &mut Ui, app: &mut App, pal: &Pal) {
    theme::section_header(ui, pal, "Keys");
    ui.horizontal(|ui| {
        ui.label(RichText::new("Push to talk (hold)").size(13.0).color(pal.ink));
        field(ui, pal, &mut app.hotkey_draft, "ctrl+space", 150.0, false);
        if theme::secondary_button(ui, pal, "Apply").clicked() {
            if hotkey::parse_talk(app.hotkey_draft.trim()).is_some() {
                app.cfg.talk_hotkey = app.hotkey_draft.trim().to_ascii_lowercase();
                app.hotkey_note = None;
                app.apply_config();
            } else {
                app.hotkey_note =
                    Some("Use a modifier plus a key, for example ctrl+space or alt+shift+d.".into());
            }
        }
    });
    if let Some(note) = &app.hotkey_note {
        hint_label(ui, pal, note);
    }
    ui.add_space(6.0);
    ui.horizontal(|ui| {
        ui.label(RichText::new("Open the command box").size(13.0).color(pal.ink));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            theme::keycap(ui, pal, "Ctrl + Alt + Space");
        });
    });
    ui.horizontal(|ui| {
        ui.label(RichText::new("Stop everything").size(13.0).color(pal.ink));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            theme::keycap(ui, pal, "Esc Esc");
        });
    });
    ui.horizontal(|ui| {
        ui.label(RichText::new("Confirm / cancel").size(13.0).color(pal.ink));
        ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
            theme::keycap(ui, pal, "Esc");
            theme::keycap(ui, pal, "Enter");
        });
    });
    hint_label(
        ui,
        pal,
        "Esc twice always stops everything and cannot be changed. The open shortcut is Ctrl+Alt+Space from any app, or click the tray icon.",
    );
}

fn settings_privacy(ui: &mut Ui, app: &mut App, pal: &Pal) {
    theme::section_header(ui, pal, "What leaves your PC");
    let private = app.cfg.private().is_some();
    ui.horizontal(|ui| {
        if theme::link_button(ui, pal, if !private { "● Whole screen" } else { "○ Whole screen" }).clicked() {
            app.cfg.private_app.clear();
        }
        if theme::link_button(
            ui,
            pal,
            if private { "● Private mode: one app" } else { "○ Private mode: one app" },
        )
        .clicked()
        {
            if app.cfg.private_app.trim().is_empty() {
                app.cfg.private_app = "notepad".into();
            }
        }
    });
    if app.cfg.private().is_some() {
        ui.horizontal(|ui| {
            ui.label(RichText::new("App (exe name)").size(13.0).color(pal.ink));
            let mut name = app.cfg.private_app.clone();
            if field(ui, pal, &mut name, "notepad", 170.0, false).changed() {
                app.cfg.private_app = name;
            }
        });
        hint_label(
            ui,
            pal,
            "Only that app's windows are sent; everything else is blacked out, and Freefall reads and acts in that app only. Background mode needs Private mode.",
        );
    } else {
        hint_label(
            ui,
            pal,
            "Every window on your main display streams to the model while Freefall runs, plus your voice and the text of the app you are using.",
        );
    }
    ui.add_space(8.0);
    if toggle_row(
        ui,
        pal,
        "Show the companion overlay",
        "Drawings and ink shapes appear on screen. Nothing on the overlay is captured unless the model sees its drawings.",
        app.cfg.overlay,
    ) {
        app.cfg.overlay = !app.cfg.overlay;
        if !app.cfg.overlay {
            app.ink.clear();
        }
        app.apply_config();
    }
    ui.add_space(10.0);
    theme::section_header(ui, pal, "On this PC");
    hint_label(
        ui,
        pal,
        &format!("Settings, history and encrypted keys: {}", config::data_dir().display()),
    );
    hint_label(
        ui,
        pal,
        "The microphone opens only while you hold the talk shortcut. Esc twice stops everything at once.",
    );
    apply_button(ui, app, pal, "Save & reconnect");
}

fn settings_about(ui: &mut Ui, app: &mut App, pal: &Pal) {
    ui.add_space(8.0);
    ui.horizontal(|ui| {
        theme::drop_mark(ui, 40.0);
        ui.vertical(|ui| {
            ui.label(RichText::new("Freefall").size(20.0).strong().color(pal.ink));
            ui.label(
                RichText::new(format!(
                    "Version {}. Open source, model-agnostic.",
                    env!("CARGO_PKG_VERSION")
                ))
                .size(12.0)
                .color(pal.ink2),
            );
        });
    });
    ui.add_space(12.0);
    theme::section_header(ui, pal, "Brain");
    hint_label(ui, pal, &format!("Brain URL: {}", app.cfg.brain_url));
    let (text, _) = status_text(app, pal);
    hint_label(ui, pal, &format!("Status: {text}"));
    if let Some(p) = &app.provider {
        hint_label(ui, pal, &format!("Provider: {p}"));
    }
    if let Some(d) = &app.decider {
        hint_label(ui, pal, &format!("Decider: {d}"));
    }
    hint_label(
        ui,
        pal,
        "The Windows client reuses the shared Rust core and the Windows backends of freefall-windows.",
    );
    ui.add_space(10.0);
    theme::section_header(ui, pal, "Recent log");
    theme::card_with(ui, pal, |ui| {
        if app.log.is_empty() {
            hint_label(ui, pal, "Nothing logged yet.");
        } else {
            for line in app.log.iter().rev().take(20) {
                ui.add(
                    Label::new(
                        RichText::new(line)
                            .font(theme::doc(10.5))
                            .color(pal.ink2),
                    )
                    .wrap(),
                );
            }
        }
    });
}

// ----------------------------------------------------------------- history

pub fn history(ui: &mut Ui, app: &mut App, pal: &Pal) {
    let ctx = ui.ctx().clone();
    egui::Panel::top("ff-history-top")
        .frame(
            Frame::NONE
                .fill(pal.window_bg)
                .inner_margin(Margin::symmetric(14, 10)),
        )
        .show(ui, |ui| {
            ui.horizontal(|ui| {
                if theme::link_button(ui, pal, "Back").clicked() {
                    app.open_view(View::Popover, &ctx);
                }
                ui.label(RichText::new("History").size(16.0).strong().color(pal.ink));
                ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                    if !app.history.entries.is_empty()
                        && theme::link_button(ui, pal, "Clear all").clicked()
                    {
                        app.history.clear();
                        let _ = app.history.save();
                        app.history_selected = None;
                    }
                    field(ui, pal, &mut app.history_query, "Search tasks", 200.0, false);
                });
            });
            theme::hairline(ui, pal);
        });

    let query = app.history_query.trim().to_lowercase();
    let filtered: Vec<(usize, Entry)> = app
        .history
        .entries
        .iter()
        .enumerate()
        .filter(|(_, e)| query.is_empty() || e.title.to_lowercase().contains(&query))
        .map(|(i, e)| (i, e.clone()))
        .collect();

    egui::Panel::left("ff-history-list")
        .exact_size(300.0)
        .resizable(false)
        .frame(
            Frame::NONE
                .fill(pal.surface_sunken)
                .inner_margin(Margin::symmetric(10, 10)),
        )
        .show(ui, |ui| {
            egui::ScrollArea::vertical()
                .id_salt("ff-history-scroll")
                .auto_shrink([false, false])
                .show(ui, |ui| {
                    if filtered.is_empty() {
                        hint_label(
                            ui,
                            pal,
                            if query.is_empty() {
                                "No tasks yet."
                            } else {
                                "No tasks match your search."
                            },
                        );
                    }
                    for (idx, e) in &filtered {
                        let selected = app.history_selected == Some(*idx);
                        let fill = if selected {
                            pal.canopy_soft
                        } else {
                            Color32::TRANSPARENT
                        };
                        Frame::NONE
                            .fill(fill)
                            .corner_radius(CornerRadius::same(6))
                            .inner_margin(Margin::symmetric(6, 5))
                            .show(ui, |ui| {
                                ui.set_width(ui.available_width());
                                let resp = ui.horizontal(|ui| {
                                    theme::step_glyph(
                                        ui,
                                        pal,
                                        if e.landed() {
                                            StepStatus::Done
                                        } else {
                                            StepStatus::Failed
                                        },
                                        0.0,
                                    );
                                    ui.add(
                                        Label::new(
                                            RichText::new(&e.title)
                                                .size(12.5)
                                                .color(pal.ink),
                                        )
                                        .truncate(),
                                    );
                                    ui.with_layout(Layout::right_to_left(Align::Center), |ui| {
                                        ui.label(
                                            RichText::new(theme::format_duration(e.duration_s))
                                                .font(theme::doc(10.5))
                                                .color(pal.ink3),
                                        );
                                    });
                                });
                                if resp.response.interact(Sense::click()).clicked() {
                                    app.history_selected = Some(*idx);
                                }
                            });
                    }
                });
        });

    egui::CentralPanel::default()
        .frame(Frame::NONE.fill(pal.window_bg).inner_margin(Margin::symmetric(20, 14)))
        .show(ui, |ui| {
            let chosen = app
                .history_selected
                .and_then(|i| app.history.entries.get(i).cloned())
                .or_else(|| filtered.first().map(|(_, e)| e.clone()));
            let Some(e) = chosen else {
                hint_label(ui, pal, "No task selected.");
                return;
            };
            egui::ScrollArea::vertical()
                .id_salt("ff-history-detail")
                .auto_shrink([false, false])
                .show(ui, |ui| {
                    ui.label(RichText::new(&e.title).size(18.0).strong().color(pal.ink));
                    let state_word = match e.state.as_str() {
                        "done" => "done",
                        "stopped" => "stopped",
                        _ => "failed",
                    };
                    hint_label(
                        ui,
                        pal,
                        &format!(
                            "{} \u{00B7} {} \u{00B7} {} \u{00B7} {}",
                            state_word,
                            format_ago(e.started),
                            theme::format_duration(e.duration_s),
                            e.provider.clone().unwrap_or_else(|| "unknown model".into())
                        ),
                    );
                    ui.add_space(10.0);
                    if let Some(answer) = &e.answer {
                        theme::card_with(ui, pal, |ui| {
                            ui.label(RichText::new("Answer").size(11.0).color(pal.ink3));
                            ui.add(
                                Label::new(
                                    RichText::new(answer)
                                        .size(13.0)
                                        .color(pal.ink),
                                )
                                .selectable(true)
                                .wrap(),
                            );
                        });
                        ui.add_space(10.0);
                    }
                    ui.horizontal(|ui| {
                        if theme::secondary_button(ui, pal, "Replay in Dry-run").clicked() {
                            let title = e.title.clone();
                            app.ask(&title, true);
                            app.open_view(View::Popover, &ctx);
                        }
                        if theme::secondary_button(ui, pal, "Copy title").clicked() {
                            ctx.copy_text(e.title.clone());
                        }
                        if theme::secondary_button(ui, pal, "Copy answer").clicked()
                            && let Some(a) = &e.answer
                        {
                            ctx.copy_text(a.clone());
                        }
                    });
                });
        });
}

// ----------------------------------------------------------------- overlay

fn screen_size() -> (i32, i32) {
    use windows::Win32::UI::WindowsAndMessaging::{GetSystemMetrics, SM_CXSCREEN, SM_CYSCREEN};
    // SAFETY: GetSystemMetrics reads process-wide display metrics.
    unsafe { (GetSystemMetrics(SM_CXSCREEN), GetSystemMetrics(SM_CYSCREEN)) }
}

pub fn overlay(ctx: &egui::Context, ink: &[InkShape]) {
    let (sw, sh) = screen_size();
    if sw <= 0 || sh <= 0 {
        return;
    }
    let ppp = ctx.pixels_per_point().max(0.5);
    let size = egui::vec2(sw as f32 / ppp, sh as f32 / ppp);
    let builder = egui::ViewportBuilder::default()
        .with_title("Freefall Overlay")
        .with_position([0.0, 0.0])
        .with_inner_size(size)
        .with_decorations(false)
        .with_transparent(true)
        .with_always_on_top()
        .with_active(false)
        .with_taskbar(false)
        .with_mouse_passthrough(true)
        .with_resizable(false)
        .with_close_button(false)
        .with_visible(true);
    let shapes = ink.to_vec();
    ctx.show_viewport_immediate(
        egui::ViewportId::from_hash_of("freefall-ink-overlay"),
        builder,
        move |ui, _class| {
            let ppp = ui.ctx().pixels_per_point().max(0.5);
            let painter = ui.painter();
            for s in &shapes {
                draw_ink(painter, s, ppp);
            }
        },
    );
}

fn num(v: &serde_json::Value, key: &str) -> Option<f32> {
    v.get(key).and_then(|x| x.as_f64()).map(|x| x as f32)
}

fn num_or(v: &serde_json::Value, key: &str, default: f32) -> f32 {
    num(v, key).unwrap_or(default)
}

fn draw_ink(painter: &egui::Painter, s: &InkShape, ppp: f32) {
    let p = &s.params;
    let color = s.color;
    let fill = with_alpha(color, 36);
    let stroke = Stroke::new(2.2, color);
    // Ink arrives in screenshot pixels (physical); egui paints in points.
    let pt = |x: f32, y: f32| Pos2::new(x / ppp, y / ppp);
    match s.shape.as_str() {
        "rect" | "box" | "inspect" | "highlight" => {
            let (Some(x), Some(y), Some(w), Some(h)) =
                (num(p, "x"), num(p, "y"), num(p, "w"), num(p, "h"))
            else {
                return;
            };
            let rect = Rect::from_min_size(pt(x, y), Vec2::new(w / ppp, h / ppp));
            let fill = if s.shape == "highlight" {
                with_alpha(color, 60)
            } else {
                fill
            };
            painter.rect_filled(rect, CornerRadius::same(4), fill);
            painter.rect_stroke(rect, CornerRadius::same(4), stroke, StrokeKind::Inside);
        }
        "ellipse" => {
            let (Some(x), Some(y), Some(w), Some(h)) =
                (num(p, "x"), num(p, "y"), num(p, "w"), num(p, "h"))
            else {
                return;
            };
            let rect = Rect::from_min_size(pt(x, y), Vec2::new(w / ppp, h / ppp));
            painter.rect_filled(rect, CornerRadius::same(30), fill);
            painter.rect_stroke(rect, CornerRadius::same(30), stroke, StrokeKind::Inside);
        }
        "circle" => {
            // The live agent draws a find highlight as `x, y, w, h`; the
            // legacy circle is centre + radius.
            let centre_r: Option<(Pos2, f32)> = if let (Some(x), Some(y), Some(r)) =
                (num(p, "x"), num(p, "y"), num(p, "r"))
            {
                Some((pt(x, y), r))
            } else if let (Some(x), Some(y), Some(w), Some(h)) =
                (num(p, "x"), num(p, "y"), num(p, "w"), num(p, "h"))
            {
                Some((pt(x + w / 2.0, y + h / 2.0), w.max(h) / 2.0))
            } else {
                None
            };
            let Some((c, rad)) = centre_r else {
                return;
            };
            painter.circle_filled(c, rad, fill);
            painter.circle_stroke(c, rad, stroke);
        }
        "line" => {
            let (Some(x1), Some(y1), Some(x2), Some(y2)) =
                (num(p, "x1"), num(p, "y1"), num(p, "x2"), num(p, "y2"))
            else {
                return;
            };
            painter.line_segment([pt(x1, y1), pt(x2, y2)], stroke);
        }
        "arrow" => {
            let (Some(x1), Some(y1), Some(x2), Some(y2)) =
                (num(p, "x1"), num(p, "y1"), num(p, "x2"), num(p, "y2"))
            else {
                return;
            };
            let a = pt(x1, y1);
            let b = pt(x2, y2);
            painter.arrow(a, b - a, Stroke::new(2.6, color));
        }
        "stroke" => {
            if let Some(arr) = p.get("points").and_then(|v| v.as_array()) {
                let pts: Vec<Pos2> = arr
                    .iter()
                    .filter_map(|v| {
                        let pair = v.as_array()?;
                        let x = pair.first()?.as_f64()? as f32;
                        let y = pair.get(1)?.as_f64()? as f32;
                        Some(pt(x, y))
                    })
                    .collect();
                if pts.len() >= 2 {
                    painter.add(egui::Shape::line(pts, Stroke::new(3.0, color)));
                }
            }
        }
        "step" => {
            let (Some(x), Some(y)) = (num(p, "x"), num(p, "y")) else {
                return;
            };
            let k = num_or(p, "k", num_or(p, "n", 1.0)).round() as i32;
            let c = pt(x, y);
            painter.circle_filled(c, 12.0, color);
            painter.circle_stroke(c, 12.0, Stroke::new(1.5, Color32::WHITE));
            painter.text(
                c,
                Align2::CENTER_CENTER,
                k.to_string(),
                FontId::proportional(12.0),
                Color32::WHITE,
            );
        }
        "text" | "label" | "card" | "answer" => {
            let (Some(x), Some(y)) = (num(p, "x"), num(p, "y")) else {
                return;
            };
            let Some(text) = p
                .get("text")
                .and_then(|v| v.as_str())
                .or_else(|| p.as_str())
            else {
                return;
            };
            let galley = painter.layout_no_wrap(
                text.to_string(),
                FontId::proportional(14.0),
                Color32::WHITE,
            );
            let pos = pt(x, y);
            let bg = Rect::from_min_size(pos, galley.size()).expand(6.0);
            painter.rect_filled(bg, CornerRadius::same(6), Color32::from_rgba_unmultiplied(20, 22, 28, 210));
            painter.rect_stroke(
                bg,
                CornerRadius::same(6),
                Stroke::new(1.0, with_alpha(color, 180)),
                StrokeKind::Inside,
            );
            painter.galley(pos + Vec2::new(0.0, 0.0), galley, Color32::WHITE);
        }
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn status_label_is_ready_when_paused_or_idle() {
        egui::__run_test_ui(|ui| {
            let pal = Pal::of(ui);
            assert_eq!(status_for(ConnState::Off, "", &pal).0, "Not connected");
            assert_eq!(status_for(ConnState::Connected, "Paused", &pal).0, "Ready");
            assert_eq!(status_for(ConnState::Connected, "Working", &pal).0, "Working");
            assert_eq!(status_for(ConnState::Stopped, "Working", &pal).0, "Stopped");
            assert_eq!(status_for(ConnState::Unreachable, "", &pal).0, "Not reachable");
        });
    }
}
