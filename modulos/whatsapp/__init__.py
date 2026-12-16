# -*- coding: utf-8 -*-
"""Integración de WhatsApp para Atlas.
Desde fuera solo se usan RouterDeWhatsApp(gui), conectar() y procesar(evento).
"""
__all__ = ["RouterDeWhatsApp"]


def __getattr__(nombre):
    """Carga RouterDeWhatsApp al pedirlo, no al importar el paquete. Así una pieza suelta
    (bridge_manager.has_saved_session) no arrastra el router ni sus dependencias.
    """
    if nombre == "RouterDeWhatsApp":
        from modulos.whatsapp.router import RouterDeWhatsApp
        return RouterDeWhatsApp
    raise AttributeError(f"modulos.whatsapp no tiene '{nombre}'")
