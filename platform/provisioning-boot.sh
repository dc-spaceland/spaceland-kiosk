# Shared boot topology for the one-time installer and the ordering repair.
# Cloud-init 25.2's final stage is explicitly After=multi-user.target.
# The kiosk web stack must not have direct startup links to that target.
KIOSK_INIT=spaceland-kiosk-init.service
KIOSK_WEB=spaceland-kiosk-web.service

configure_startup_chain() {
    # Disable is intentionally NOT --now: leave the running services intact.
    systemctl disable nginx.service "$KIOSK_WEB"
    systemctl reenable "$KIOSK_INIT"
    systemctl daemon-reload
}

has_dependency() {
    local value
    value="$(systemctl show "$1" -p "$2" --value)" || return 1
    case " ${value//$'\n'/ } " in
        *" $3 "*) return 0 ;;
        *) return 1 ;;
    esac
}

verify_startup_chain() {
    local service relation
    for service in "$KIOSK_INIT" nginx.service "$KIOSK_WEB"; do
        for relation in Wants Requires; do
            if has_dependency multi-user.target "$relation" "$service"; then
                echo "Boot ordering conflict: multi-user.target still pulls in $service." >&2
                return 1
            fi
        done
    done
    has_dependency cloud-final.service Wants "$KIOSK_INIT" || {
        echo "Cloud-init final stage does not pull in provisioning." >&2; return 1;
    }
    has_dependency "$KIOSK_INIT" After cloud-final.service || {
        echo "Provisioning does not wait for Cloud-init." >&2; return 1;
    }
    for service in nginx.service "$KIOSK_WEB"; do
        has_dependency "$KIOSK_INIT" Wants "$service" &&
        has_dependency "$service" After "$KIOSK_INIT" &&
        has_dependency "$service" Requires "$KIOSK_INIT" || {
            echo "Incorrect provisioning dependency for $service." >&2; return 1;
        }
    done
    echo "PASS: Cloud-init -> provisioning -> web stack; no direct multi-user startup links."
}
