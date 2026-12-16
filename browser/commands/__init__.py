"""Registro de los comandos de navegador de Atlas.

Importar el paquete registra los comandos en action_registry.
"""
from core.registry import action_registry 

import browser.commands.navigation   
import browser.commands.dom          
import browser.commands.interaction  
import browser.commands.wait         
import browser.commands.system       
