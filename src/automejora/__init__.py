"""
Automejora asistida: el ciclo que arranca la orden "jarvis mejorate <explicacion>".

``orden`` reconoce la orden; ``puntero`` y ``roadmap`` leen y escriben el estado
de trabajo de ``mejora/``; ``operacion`` guarda la operacion en curso (una sola);
``paquete`` y ``solicitud`` preparan y validan lo que se pide al proveedor;
``workspace`` aisla los cambios en una copia; ``proveedor`` y ``asistente`` son
las fronteras con el exterior, y ``ciclo`` lo encadena todo.

Nada de este paquete es una accion registrada: ni el modelo, ni un alias ni una
sugerencia pueden arrancar el ciclo.
"""
